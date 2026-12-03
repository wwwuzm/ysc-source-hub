#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""影视仓源自动采集 / 探测 / 过滤脚本。

流程：
  1. 读取 config/sources.txt 中的公开接口种子
  2. 抓取每个种子，自动展开多仓索引 / 提取 sites 数组
  3. 按规则剔除 VIP / 付费 / 验证码 / 疑似需要登录的源
  4. 对剩余站点发起探测请求，只保留能返回真实视频数据的源
  5. 输出 docs/config.json（影视仓可直接导入的单仓配置）和 docs/report.json

用法：python scripts/collect.py
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone, timedelta
from pathlib import Path
from urllib.parse import quote, urlsplit, urlunsplit

import requests

ROOT = Path(__file__).resolve().parent.parent
CONFIG_DIR = ROOT / "config"
DOCS_DIR = ROOT / "docs"
SEEDS_FILE = CONFIG_DIR / "sources.txt"
RULES_FILE = CONFIG_DIR / "rules.json"
BLACKLIST_FILE = CONFIG_DIR / "blacklist.txt"
OUT_CONFIG = DOCS_DIR / "config.json"
OUT_REPORT = DOCS_DIR / "report.json"
OUT_LINKS = DOCS_DIR / "links.txt"

# GitHub 仓库标识，用于生成电视可访问的加速直链。
# Actions 里自动注入 GITHUB_REPOSITORY（形如 owner/repo）；本地可手动设置。
REPO_SLUG = os.environ.get("GITHUB_REPOSITORY", "").strip()
REPO_OWNER, _, REPO_NAME = REPO_SLUG.partition("/")
DEFAULT_BRANCH = os.environ.get("DEFAULT_BRANCH", "main").strip() or "main"

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/122.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
}

# ---------------------------------------------------------------- 工具函数


def log(msg: str) -> None:
    print(f"[{datetime.now().strftime('%H:%M:%S')}] {msg}", flush=True)


def load_rules() -> dict:
    with open(RULES_FILE, "r", encoding="utf-8") as f:
        return json.load(f)


def load_seeds() -> list[str]:
    urls: list[str] = []
    if not SEEDS_FILE.exists():
        return urls
    with open(SEEDS_FILE, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            urls.append(normalize_url(line))
    return list(dict.fromkeys(urls))


def load_blacklist() -> list[str]:
    if not BLACKLIST_FILE.exists():
        return []
    with open(BLACKLIST_FILE, "r", encoding="utf-8") as f:
        return [ln.strip() for ln in f if ln.strip() and not ln.strip().startswith("#")]


def normalize_url(url: str) -> str:
    """修正首尾空白、中文域名(IDNA)、结尾逗号等常见问题。"""
    url = url.strip().rstrip(",;")
    if not url:
        return ""
    if not re.match(r"^https?://", url, re.I):
        return ""
    parts = urlsplit(url)
    host = parts.hostname or ""
    try:
        ascii_host = host.encode("idna").decode("ascii")
    except Exception:
        ascii_host = host
    netloc = ascii_host
    if parts.port:
        netloc += f":{parts.port}"
    if parts.username:
        netloc = f"{parts.username}@{netloc}"
    return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))


def fetch(url: str, timeout: int) -> tuple[int, str, str]:
    """返回 (status_code, text, error)。"""
    if not url:
        return 0, "", "empty url"
    try:
        resp = requests.get(url, headers=HEADERS, timeout=timeout, allow_redirects=True)
        return resp.status_code, resp.text, ""
    except Exception as exc:  # noqa: BLE001
        return 0, "", f"{type(exc).__name__}: {exc}"[:160]


def parse_json_loose(text: str):
    """宽松解析 JSON：容忍 BOM、前后杂文本。"""
    if not text:
        return None, "empty"
    cleaned = text.strip().lstrip("\ufeff")
    try:
        return json.loads(cleaned), ""
    except Exception:
        pass
    # 截取第一个 { 或 [ 到末尾，再尝试
    for opener, closer in (("{", "}"), ("[", "]")):
        i = cleaned.find(opener)
        j = cleaned.rfind(closer)
        if i != -1 and j > i:
            try:
                return json.loads(cleaned[i:j + 1]), ""
            except Exception:
                pass
    return None, "not json"


def hit_keywords(text: str, keywords: list[str]) -> str | None:
    if not text:
        return None
    low = text.lower()
    for kw in keywords:
        if kw.lower() in low:
            return kw
    return None


def extract_video_count(data) -> int:
    """从各种常见返回结构中数出视频条数。"""
    if isinstance(data, list):
        return sum(1 for item in data if isinstance(item, dict))
    if not isinstance(data, dict):
        return 0
    for key in ("list", "data", "videos", "results", "items"):
        val = data.get(key)
        if isinstance(val, list):
            n = sum(1 for item in val if isinstance(item, dict))
            if n:
                return n
        elif isinstance(val, dict):
            n = extract_video_count(val)
            if n:
                return n
    return 0


# ---------------------------------------------------------------- 采集站点


def extract_sites(data, origin: str, depth: int = 0, timeout: int = 12) -> list[dict]:
    """从配置内容中提取站点。自动展开多仓索引 urls。"""
    sites: list[dict] = []

    if isinstance(data, dict):
        # 多仓索引：{"urls": ["配置地址", ...]}
        if "urls" in data and isinstance(data["urls"], list) and depth < 2:
            children: list[tuple[str, dict]] = []
            for child in data["urls"][:40]:
                if not isinstance(child, str):
                    continue
                child_url = normalize_url(child)
                if not child_url:
                    continue
                code, text, err = fetch(child_url, timeout)
                if code != 200:
                    continue
                child_data, _ = parse_json_loose(text)
                if child_data:
                    children.append((child_url, child_data))
            log(f"    多仓索引 {origin[:60]}... 展开 {len(children)} 个子配置")
            with ThreadPoolExecutor(max_workers=8) as ex:
                futs = {ex.submit(extract_sites, d, u, depth + 1, timeout): u for u, d in children}
                for fut in as_completed(futs):
                    try:
                        sites.extend(fut.result())
                    except Exception:
                        pass
            return sites

        if "sites" in data and isinstance(data["sites"], list):
            for s in data["sites"]:
                if isinstance(s, dict):
                    s = dict(s)
                    s["_origin"] = origin
                    sites.append(s)
            return sites

        # LibreTV 订阅格式：{"sources": [{"name":..., "url": "api.php/provide/vod"}]}
        if "sources" in data and isinstance(data["sources"], list):
            for s in data["sources"]:
                if isinstance(s, dict) and s.get("url"):
                    sites.append({
                        "name": s.get("name", ""),
                        "api": s["url"],
                        "type": 1,
                        "_origin": origin,
                    })
            return sites

        if "api" in data:
            s = dict(data)
            s["_origin"] = origin
            return [s]

    elif isinstance(data, list):
        for s in data:
            if isinstance(s, dict) and ("api" in s or "url" in s):
                s = dict(s)
                s["_origin"] = origin
                sites.append(s)
    return sites


def harvest_one(seed: str, rules: dict) -> list[dict]:
    code, text, err = fetch(seed, rules["request_timeout"])
    if code != 200:
        log(f"    种子不可用 [{code}] {seed[:70]} {err}")
        return []
    data, perr = parse_json_loose(text)
    if not data:
        log(f"    种子非JSON {seed[:70]} {perr}")
        return []
    sites = extract_sites(data, seed, 0, rules["request_timeout"])
    log(f"    种子 {seed[:60]}... 提取 {len(sites)} 个站点")
    return sites


# ---------------------------------------------------------------- 静态规则过滤


def static_filter(site: dict, rules: dict, blacklist: list[str]) -> tuple[bool, str]:
    name = str(site.get("name", ""))
    api = str(site.get("api", site.get("url", "")))
    origin = str(site.get("_origin", ""))

    # 严格模式：只保留影视仓可直接解析的标准 HTTP CMS 接口。
    # 插件源（csp_xxx / type=3 / .js / .jar / spider）依赖外部脚本库，
    # 导入单仓配置后影视仓会因缺少脚本而报"加载 JAR 失败"，必须剔除。
    is_http = api.startswith(("http://", "https://"))

    if rules.get("only_standard_cms", False):
        stype = str(site.get("type", "1"))
        # 顶层带 spider/jar 字段 → 依赖脚本，剔除
        if site.get("spider") or site.get("jar"):
            return False, "依赖spider/jar脚本"
        # ext 是字符串且指向脚本文件 → 剔除
        ext = site.get("ext")
        if isinstance(ext, str) and ext.strip().lower().endswith((".js", ".jar")):
            return False, "ext指向脚本文件"
        # type 非 1（0/1 是标准 CMS，3/4 是插件）→ 剔除
        if stype not in {"0", "1"}:
            return False, f"非标准CMS类型(type={stype})"
        # api 非 http → 剔除
        if not is_http:
            return False, "非HTTP接口"
        # api 指向脚本文件 → 剔除
        if api.lower().endswith((".js", ".jar", ".txt")):
            return False, "api指向脚本文件"
    else:
        if not is_http and not rules.get("keep_unknown", False):
            return False, "非HTTP接口"

    # 名称关键词（VIP / 会员 / 验证码 / 付费 …）
    hit = hit_keywords(name + " " + api, rules["block_name_keywords"])
    if hit:
        return False, f"名称/接口命中VIP类关键词:{hit}"

    hit = hit_keywords(api, rules["block_url_keywords"])
    if hit:
        return False, f"接口命中屏蔽关键词:{hit}"

    # 域名关键词：api.php/provide/vod 后面的查询串不算域名
    host = urlsplit(api).hostname or ""
    if host:
        hit = hit_keywords(host, rules["block_domain_keywords"])
        if hit:
            return False, f"域名命中屏蔽关键词:{hit}"

    # 来源配置本身含 vip 字样，整体不可信
    hit = hit_keywords(origin, rules["block_name_keywords"] + rules["block_url_keywords"])
    if hit:
        return False, f"来源配置含VIP字样:{hit}"

    for word in blacklist:
        if word and word.lower() in (name + " " + api).lower():
            return False, f"自定义黑名单:{word}"

    return True, ""


# ---------------------------------------------------------------- 可用性探测


def probe_site(site: dict, rules: dict) -> tuple[str, str, int]:
    """返回 (状态, 说明, 视频条数)。状态: ok / dead / blocked。"""
    api = str(site.get("api", site.get("url", ""))).strip()
    # 严格模式下所有源都必须是真实 HTTP CMS 接口，非 HTTP 一律不可用。
    if not api.startswith(("http://", "https://")):
        if rules.get("only_standard_cms", False):
            return "dead", "非HTTP接口(严格模式)", 0
        return "ok", "插件源(名称规则已过滤)", 0
    sep = "&" if "?" in api else "?"
    timeout = rules["request_timeout"]
    keywords = rules["probe_keywords"] or [""]

    for kw in keywords:
        q = quote(kw)
        candidates = [
            f"{api}{sep}ac=videolist&wd={q}",
            f"{api}{sep}ac=detail&wd={q}",
            f"{api}{sep}wd={q}",
            f"{api}{sep}ac=videolist",
        ]
        for url in candidates:
            code, text, err = fetch(url, timeout)
            if code != 200 or not text:
                continue

            hit = hit_keywords(text[:2000], rules["block_response_keywords"])
            if hit:
                return "blocked", f"响应要求验证/登录:{hit}", 0

            data, _ = parse_json_loose(text)
            if data is None:
                continue
            count = extract_video_count(data)
            if count >= rules["min_videos"]:
                return "ok", "探测成功", count
    return "dead", "无有效视频数据或超时", 0


# ---------------------------------------------------------------- 生成电视可用直链


def build_access_links() -> list[dict]:
    """生成多组影视仓配置直链，优先列出国内电视可访问的加速地址。"""
    links: list[dict] = []
    if not REPO_OWNER or not REPO_NAME:
        return links

    raw = f"https://raw.githubusercontent.com/{REPO_OWNER}/{REPO_NAME}/{DEFAULT_BRANCH}/docs/config.json"
    raw_master = raw.replace(f"/{DEFAULT_BRANCH}/", "/master/")
    jsdelivr = f"https://cdn.jsdelivr.net/gh/{REPO_OWNER}/{REPO_NAME}@{DEFAULT_BRANCH}/docs/config.json"
    pages = f"https://{REPO_OWNER}.github.io/{REPO_NAME}/config.json"

    # 每个加速器的 raw / master 两种写法都列出，影视仓逐个填即可
    candidates = [
        ("gh-proxy(raw)", f"https://gh-proxy.com/{raw}", "推荐，国内访问快"),
        ("ghfast(raw)", f"https://ghfast.top/{raw}", "备用加速"),
        ("jsDelivr CDN", jsdelivr, "CDN，稳定性好"),
        ("fastly CDN", f"https://fastly.jsdelivr.net/gh/{REPO_OWNER}/{REPO_NAME}@{DEFAULT_BRANCH}/docs/config.json", "jsDelivr备用节点"),
        ("gh-proxy(master)", f"https://gh-proxy.com/{raw_master}", "分支名备用"),
        ("GitHub Pages", pages, "原生域名，电视若可直连 github.io 用这个"),
    ]
    seen = set()
    for name, url, note in candidates:
        if url in seen:
            continue
        seen.add(url)
        links.append({"name": name, "url": url, "note": note})
    return links


def write_links(links: list[dict]) -> None:
    """写出 links.txt 供电视端手动抄写，同时写入 report.json。"""
    if not links:
        return
    lines = [
        "影视仓配置地址（从上往下依次尝试，哪个能加载用哪个）",
        "=" * 60,
        "",
    ]
    for i, item in enumerate(links, 1):
        lines += [f"[{i}] {item['name']}  - {item['note']}", item["url"], ""]
    OUT_LINKS.write_text("\n".join(lines), encoding="utf-8")


# ---------------------------------------------------------------- 主流程


def main() -> int:
    log("=== 影视仓源采集开始 ===")
    rules = load_rules()
    seeds = load_seeds()
    blacklist = load_blacklist()
    log(f"种子 {len(seeds)} 条，屏蔽词 {len(rules['block_name_keywords'])} 组")

    # 1. 采集
    raw_sites: list[dict] = []
    with ThreadPoolExecutor(max_workers=min(8, len(seeds) or 1)) as ex:
        futs = [ex.submit(harvest_one, s, rules) for s in seeds]
        for fut in as_completed(futs):
            try:
                raw_sites.extend(fut.result())
            except Exception as exc:  # noqa: BLE001
                log(f"    采集异常: {exc}")

    # 去重（按 api）
    dedup: dict[str, dict] = {}
    for s in raw_sites:
        api = str(s.get("api", s.get("url", ""))).strip()
        if not api:
            continue
        if api not in dedup:
            dedup[api] = s
    sites = list(dedup.values())
    log(f"共提取 {len(raw_sites)} 个站点，去重后 {len(sites)} 个")

    # 2. 静态规则过滤
    static_passed: list[dict] = []
    rejected: list[dict] = []
    for s in sites:
        ok, reason = static_filter(s, rules, blacklist)
        if ok:
            static_passed.append(s)
        else:
            rejected.append({
                "name": str(s.get("name", "")),
                "api": str(s.get("api", s.get("url", ""))),
                "reason": reason,
            })
    log(f"静态规则过滤后剩余 {len(static_passed)} 个（剔除 {len(rejected)}）")

    # 3. 可用性探测
    passed: list[dict] = []
    with ThreadPoolExecutor(max_workers=rules["max_workers"]) as ex:
        futs = {ex.submit(probe_site, s, rules): s for s in static_passed}
        for fut in as_completed(futs):
            s = futs[fut]
            try:
                status, detail, count = fut.result()
            except Exception as exc:  # noqa: BLE001
                status, detail, count = "dead", f"探测异常: {exc}", 0
            name = str(s.get("name", ""))
            api = str(s.get("api", s.get("url", "")))
            if status == "ok":
                passed.append(s)
                log(f"    ✓ {name[:16]:<16} {count}条  {api[:55]}")
            else:
                rejected.append({"name": name, "api": api, "reason": detail})

    # 4. 生成最终配置
    passed.sort(key=lambda x: str(x.get("name", "")))
    final_sites: list[dict] = []
    seen_keys: set[str] = set()
    for s in passed[: rules["max_sites"]]:
        item = {k: v for k, v in s.items() if not k.startswith("_")}
        api = str(item.get("api", item.get("url", "")))
        key = str(item.get("key", ""))
        if not key or key in seen_keys:
            key = "ysc_" + hashlib.md5(api.encode("utf-8")).hexdigest()[:10]
        item["key"] = key
        seen_keys.add(key)
        item.setdefault("type", 1)
        item.setdefault("searchable", 1)
        item.setdefault("quickSearch", 1)
        item.setdefault("filterable", 1)
        final_sites.append(item)

    # 若本次全军覆没，沿用上一次的可用配置，避免影视仓拿到空配置
    fallback_used = False
    if not final_sites and OUT_CONFIG.exists():
        try:
            with open(OUT_CONFIG, "r", encoding="utf-8") as f:
                old = json.load(f)
            final_sites = old.get("sites", [])
            fallback_used = True
            log("!! 本次无可用源，沿用上一次配置")
        except Exception:
            pass

    DOCS_DIR.mkdir(parents=True, exist_ok=True)
    with open(OUT_CONFIG, "w", encoding="utf-8") as f:
        json.dump({"sites": final_sites}, f, ensure_ascii=False, indent=2)
        f.write("\n")

    now = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M:%S CST")
    links = build_access_links()
    write_links(links)
    if links:
        log(f"已生成 {len(links)} 组电视可用直链 -> {OUT_LINKS.name}")

    report = {
        "generated_at": now,
        "seed_count": len(seeds),
        "extracted": len(sites),
        "static_passed": len(static_passed),
        "available": len(final_sites),
        "rejected_count": len(rejected),
        "fallback_used": fallback_used,
        "links": links,
        "sites": [
            {"name": s.get("name", ""), "api": s.get("api", s.get("url", ""))}
            for s in final_sites
        ],
        "rejected": rejected,
    }
    with open(OUT_REPORT, "w", encoding="utf-8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
        f.write("\n")

    log(f"=== 完成：可用 {len(final_sites)} 个，剔除 {len(rejected)} 个 ===")
    log(f"配置：{OUT_CONFIG}")
    log(f"报告：{OUT_REPORT}")
    return 0 if final_sites else 1


if __name__ == "__main__":
    sys.exit(main())
