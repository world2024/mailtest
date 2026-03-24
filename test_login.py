"""单文件 Outlook 登录测试脚本（支持直连/代理）。"""

import argparse
import json
import logging
import os
import re
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed

import requests

logging.basicConfig(level=logging.WARNING)

DEFAULT_ACCOUNTS_FILE = os.path.join(os.path.dirname(__file__), "outlook_core", "test_accounts.txt")
SCND_PROXY_API = "https://proxy.scdn.io/api/get_proxy.php"
PROXY_CHECK_URL = "https://login.microsoftonline.com/common/oauth2/v2.0/authorize"
PROXY_CACHE_FILE = os.path.join(os.path.dirname(__file__), ".cache", "proxy_cache.json")
PROXY_GEO_CACHE_FILE = os.path.join(os.path.dirname(__file__), ".cache", "proxy_geo_cache.json")
EDU_SUFFIX_FILE_CANDIDATES = [
    os.path.join(os.path.dirname(__file__), "edu_public_suffixes_by_country.json"),
    os.path.join(os.path.dirname(__file__), "outlook_core", "edu_public_suffixes_by_country.json"),
]

TOKEN_ENDPOINT = "https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token"
SCOPE = "https://outlook.office.com/.default openid profile offline_access"
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/120.0.0.0 Safari/537.36"
)

ERROR_CODE_MAP = {
    "AADSTS50126": "用户名或密码错误",
    "AADSTS50034": "用户不存在",
    "AADSTS50057": "账户已禁用",
    "AADSTS50055": "密码已过期",
    "AADSTS50053": "账户被锁定，请稍后重试",
    "AADSTS50076": "需要MFA多重验证",
    "AADSTS50079": "需要MFA多重验证",
    "AADSTS53003": "管理员策略阻止访问",
    "AADSTS65001": "需要管理员授权此应用",
    "AADSTS65002": "不支持密码登录",
    "AADSTS7000218": "未启用公共客户端流",
    "AADSTS90014": "请求格式错误",
}

ACCOUNT_ERRORS = {
    "AADSTS50126", "AADSTS50034", "AADSTS50057", "AADSTS50055",
    "AADSTS65001", "AADSTS65002", "AADSTS7000218", "AADSTS90014",
}

MFA_ERRORS = {"AADSTS50076", "AADSTS50079"}

PROXY_SOURCES = [
    {
        "name": "scdn_api",
        "type": "scdn_api",
        "url": SCND_PROXY_API,
    },
    {
        "name": "proxifly_http",
        "type": "text",
        "url": "https://raw.githubusercontent.com/proxifly/free-proxy-list/main/proxies/protocols/http/data.txt",
    },
    {
        "name": "proxifly_https",
        "type": "text",
        "url": "https://raw.githubusercontent.com/proxifly/free-proxy-list/main/proxies/protocols/https/data.txt",
    },
    {
        "name": "proxifly_all",
        "type": "text",
        "url": "https://raw.githubusercontent.com/proxifly/free-proxy-list/main/proxies/all/data.txt",
    },
]

PROXY_OK_HTTP_STATUS = {200, 301, 302, 400, 401, 403, 405}


def parse_args():
    parser = argparse.ArgumentParser(description="Outlook 登录测试")
    parser.add_argument("--client-id", default=os.getenv("OUTLOOK_CLIENT_ID", "c8d53872-cc36-4a5c-bd60-35aa87248407"), help="应用 Client ID (默认读 OUTLOOK_CLIENT_ID)")
    parser.add_argument("--tenant", default=os.getenv("OUTLOOK_TENANT", "organizations"), help="租户 ID 或 organizations")
    parser.add_argument("-a", "--accounts-file", default=DEFAULT_ACCOUNTS_FILE, help="账号文件路径")
    parser.add_argument("--use-proxy", action="store_true", help="启用代理模式")
    parser.add_argument("--fixed-proxy", default="", help="指定固定代理 URL，例如 http://127.0.0.1:17880")
    parser.add_argument("--proxy-count", type=int, default=20, help="目标可用代理数量")
    parser.add_argument("--proxy-verify-limit", type=int, default=120, help="最多验证的候选代理数量")
    parser.add_argument("--proxy-timeout", type=float, default=8.0, help="代理可用性检测超时(秒)")
    parser.add_argument("--fetch-workers", type=int, default=6, help="并行拉取代理线程数")
    parser.add_argument("--validate-workers", type=int, default=40, help="并行检测代理线程数")
    parser.add_argument("--max-per-source", type=int, default=400, help="每个来源最多采集代理数")
    parser.add_argument("--cache-ttl-min", type=int, default=30, help="代理缓存有效期(分钟)")
    parser.add_argument("--geo-cache-ttl-hour", type=int, default=24, help="代理地理信息缓存有效期(小时)")
    parser.add_argument("--no-cache-read", action="store_true", help="禁用读取代理缓存")
    parser.add_argument("--no-cache-write", action="store_true", help="禁用写入代理缓存")
    parser.add_argument("--timeout-ms", type=int, default=15000, help="登录请求超时(毫秒)")
    return parser.parse_args()


def load_edu_suffix_map():
    for path in EDU_SUFFIX_FILE_CANDIDATES:
        try:
            if os.path.exists(path):
                with open(path, "r", encoding="utf-8") as f:
                    data = json.load(f)
                return data.get("by_ccTLD", {})
        except Exception:
            pass
    return {}


def detect_country_from_email(email: str, edu_suffix_map: dict):
    if "@" not in email:
        return None
    domain = email.split("@")[-1].lower()

    if edu_suffix_map:
        for country_code, suffixes in edu_suffix_map.items():
            for suffix in suffixes:
                if domain.endswith(str(suffix).lower()):
                    return country_code.upper()

    parts = domain.rsplit(".", 1)
    if len(parts) == 2:
        tld = parts[1].lower()
        tld_map = {"uk": "GB"}
        if len(tld) == 2:
            return tld_map.get(tld, tld.upper())
    return None


def parse_proxy_host(proxy_url: str):
    m = re.match(r"^https?://([^:/]+):\d+$", proxy_url)
    if not m:
        return None
    return m.group(1)


def load_geo_cache(ttl_hour: int):
    try:
        if not os.path.exists(PROXY_GEO_CACHE_FILE):
            return {}
        with open(PROXY_GEO_CACHE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
        now = int(time.time())
        ttl_sec = max(1, ttl_hour) * 3600
        result = {}
        for ip, item in data.get("items", {}).items():
            ts = int(item.get("checked_at", 0))
            if now - ts <= ttl_sec and item.get("country"):
                result[ip] = {"country": item.get("country"), "checked_at": ts}
        return result
    except Exception:
        return {}


def save_geo_cache(cache_items: dict):
    try:
        os.makedirs(os.path.dirname(PROXY_GEO_CACHE_FILE), exist_ok=True)
        payload = {"updated_at": int(time.time()), "items": cache_items}
        with open(PROXY_GEO_CACHE_FILE, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


def resolve_country_for_ip(ip: str, timeout_sec: float = 3.0):
    # 首选 ipwho.is，无 token；失败后回退 ip-api。
    try:
        r = requests.get(f"https://ipwho.is/{ip}", timeout=timeout_sec)
        d = r.json()
        if d.get("success") and d.get("country_code"):
            return str(d["country_code"]).upper()
    except Exception:
        pass
    try:
        r = requests.get(f"http://ip-api.com/json/{ip}?fields=status,countryCode", timeout=timeout_sec)
        d = r.json()
        if d.get("status") == "success" and d.get("countryCode"):
            return str(d["countryCode"]).upper()
    except Exception:
        pass
    return None


def annotate_proxy_countries(proxies_meta, geo_cache_ttl_hour: int):
    cache = load_geo_cache(geo_cache_ttl_hour)
    merged_cache = dict(cache)
    now = int(time.time())

    for item in proxies_meta:
        host = parse_proxy_host(item["proxy"])
        if host and host in cache:
            item["country"] = cache[host]["country"]
        else:
            item["country"] = None

    missing_hosts = sorted({parse_proxy_host(i["proxy"]) for i in proxies_meta if not i.get("country") and parse_proxy_host(i["proxy"])})
    if not missing_hosts:
        return

    workers = min(20, max(4, len(missing_hosts)))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(resolve_country_for_ip, ip): ip for ip in missing_hosts}
        for future in as_completed(futures):
            ip = futures[future]
            country = None
            try:
                country = future.result()
            except Exception:
                country = None
            if country:
                merged_cache[ip] = {"country": country, "checked_at": now}

    save_geo_cache(merged_cache)

    for item in proxies_meta:
        host = parse_proxy_host(item["proxy"])
        if host and host in merged_cache:
            item["country"] = merged_cache[host]["country"]


def classify_login_error(error_desc: str):
    upper = error_desc.upper()
    for code, msg in ERROR_CODE_MAP.items():
        if code in upper:
            if code in ACCOUNT_ERRORS:
                return "account_error", msg
            if code in MFA_ERRORS:
                return "mfa", msg
            return "ip_error", msg
    lower = error_desc.lower()
    if any(kw in lower for kw in ["timeout", "超时"]):
        return "network_error", "请求超时"
    if any(kw in lower for kw in ["connection", "连接", "network", "proxy"]):
        return "network_error", "网络连接失败"
    return "unknown", error_desc[:200]


class LoginProbe:
    def __init__(self, client_id: str, tenant: str, timeout_ms: int = 15000, proxy_url: str | None = None):
        self.client_id = client_id
        self.tenant = tenant or "organizations"
        self.timeout_sec = timeout_ms / 1000
        self.sess = requests.Session()
        self.sess.trust_env = False
        self.sess.headers.update({"User-Agent": UA, "Accept": "application/json"})
        self.set_proxy(proxy_url)

    def set_proxy(self, proxy_url: str | None):
        if proxy_url:
            self.sess.proxies.update({"http": proxy_url, "https": proxy_url})
        else:
            self.sess.proxies.clear()

    def login(self, username: str, password: str):
        token_url = TOKEN_ENDPOINT.format(tenant=self.tenant)
        data = {
            "client_id": self.client_id,
            "grant_type": "password",
            "username": username,
            "password": password,
            "scope": SCOPE,
        }
        try:
            resp = self.sess.post(
                token_url,
                data=data,
                headers={"Content-Type": "application/x-www-form-urlencoded"},
                timeout=self.timeout_sec,
            )
            result = resp.json()
            if "access_token" in result:
                return {"status": "success", "message": "登录成功", "error_type": "none"}
            desc = result.get("error_description", result.get("error", "登录失败"))
            err_type, friendly = classify_login_error(desc)
            return {"status": "error", "message": friendly, "error_type": err_type}
        except requests.exceptions.Timeout:
            return {"status": "error", "message": "请求超时", "error_type": "network_error"}
        except requests.exceptions.ConnectionError as e:
            return {"status": "error", "message": f"网络连接失败: {e}", "error_type": "network_error"}
        except Exception as e:
            return {"status": "error", "message": str(e), "error_type": "unknown"}


def load_proxy_cache(need_count: int, ttl_min: int):
    try:
        if not os.path.exists(PROXY_CACHE_FILE):
            return []
        with open(PROXY_CACHE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)

        created_at = int(data.get("created_at", 0))
        ttl_sec = max(1, ttl_min) * 60
        if int(time.time()) - created_at > ttl_sec:
            return []

        proxies = data.get("proxies", [])
        valid = []
        seen = set()
        for item in proxies:
            proxy = item.get("proxy")
            if not proxy or proxy in seen:
                continue
            seen.add(proxy)
            valid.append(
                {
                    "proxy": proxy,
                    "latency_ms": int(item.get("latency_ms", 99999)),
                    "status_code": item.get("status_code", 200),
                    "checked_at": int(item.get("checked_at", created_at)),
                }
            )
        if len(valid) < need_count:
            return []
        return valid[:need_count]
    except Exception:
        return []


def save_proxy_cache(proxies_meta):
    try:
        os.makedirs(os.path.dirname(PROXY_CACHE_FILE), exist_ok=True)
        payload = {
            "created_at": int(time.time()),
            "proxies": [
                {
                    "proxy": item["proxy"],
                    "latency_ms": int(item.get("latency_ms", 0)),
                    "status_code": item.get("status_code", 200),
                    "checked_at": int(item.get("checked_at", int(time.time()))),
                }
                for item in proxies_meta
            ],
        }
        with open(PROXY_CACHE_FILE, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


def normalize_proxy(raw: str):
    value = raw.strip()
    if not value:
        return None

    if value.startswith("http://") or value.startswith("https://"):
        return value

    if value.startswith("socks"):
        return None

    if re.fullmatch(r"\d{1,3}(?:\.\d{1,3}){3}:\d{2,5}", value):
        return f"http://{value}"

    return None


def _fetch_scdn(count: int):
    proxies = []
    try:
        resp = requests.get(
            SCND_PROXY_API,
            params={"protocol": "http", "count": count},
            timeout=10,
        )
        data = resp.json()
        for item in data.get("data", {}).get("proxies", []):
            normalized = normalize_proxy(item)
            if normalized:
                proxies.append(normalized)
    except Exception:
        pass
    return proxies


def _fetch_text_list(url: str, max_items: int):
    proxies = []
    try:
        resp = requests.get(url, timeout=15)
        resp.raise_for_status()
        for line in resp.text.splitlines():
            normalized = normalize_proxy(line)
            if normalized:
                proxies.append(normalized)
            if len(proxies) >= max_items:
                break
    except Exception:
        pass
    return proxies


def _fetch_one_source(source: dict, target_count: int, max_per_source: int):
    if source["type"] == "scdn_api":
        return source["name"], _fetch_scdn(max(target_count * 2, 30))
    return source["name"], _fetch_text_list(source["url"], max_per_source)


def fetch_proxies(target_count: int, fetch_workers: int, max_per_source: int):
    collected = []
    seen = set()

    print("正在从多个公共源拉取代理...")
    workers = max(1, fetch_workers)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {
            pool.submit(_fetch_one_source, source, target_count, max_per_source): source["name"]
            for source in PROXY_SOURCES
        }
        for future in as_completed(futures):
            source_name = futures[future]
            unique_count = 0
            source_proxies = []
            try:
                _, source_proxies = future.result()
            except Exception:
                source_proxies = []

            for proxy_url in source_proxies:
                if proxy_url not in seen:
                    seen.add(proxy_url)
                    collected.append(proxy_url)
                    unique_count += 1

            print(f"- {source_name}: 获取 {len(source_proxies)} 条，新增 {unique_count} 条")

    print(f"代理拉取完成，共去重后 {len(collected)} 条候选\n")
    return collected


def probe_proxy(proxy_url: str, timeout_sec: float):
    sess = requests.Session()
    sess.trust_env = False
    start = time.perf_counter()
    try:
        resp = sess.get(
            PROXY_CHECK_URL,
            timeout=timeout_sec,
            allow_redirects=False,
            proxies={"http": proxy_url, "https": proxy_url},
        )
        latency_ms = int((time.perf_counter() - start) * 1000)
        ok = resp.status_code in PROXY_OK_HTTP_STATUS
        return {
            "proxy": proxy_url,
            "ok": ok,
            "latency_ms": latency_ms,
            "status_code": resp.status_code,
            "checked_at": int(time.time()),
        }
    except Exception as e:
        latency_ms = int((time.perf_counter() - start) * 1000)
        return {
            "proxy": proxy_url,
            "ok": False,
            "latency_ms": latency_ms,
            "status_code": None,
            "error": str(e),
            "checked_at": int(time.time()),
        }


def validate_proxies(candidates, need_count: int, verify_limit: int, timeout_sec: float, workers: int):
    alive_meta = []
    checked = 0
    max_to_check = min(len(candidates), max(verify_limit, need_count))

    print(f"开始并行检测代理可用性（最多检测 {max_to_check} 条）...")
    to_check = candidates[:max_to_check]
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        futures = [pool.submit(probe_proxy, proxy_url, timeout_sec) for proxy_url in to_check]
        for future in as_completed(futures):
            checked += 1
            meta = future.result()
            if meta["ok"]:
                alive_meta.append(meta)

    alive_meta.sort(key=lambda x: (x["latency_ms"], x["proxy"]))
    selected = alive_meta[:need_count]
    for idx, meta in enumerate(selected, start=1):
        print(f"  ✓ 可用 {idx:>2}: {meta['proxy']} ({meta['latency_ms']}ms, HTTP {meta['status_code']})")

    print(f"代理检测完成：已检测 {checked}，可用 {len(alive_meta)}，入选 {len(selected)}\n")
    return selected


class ProxyRotator:
    """根据历史可用性动态选择代理，优先低失败和低使用次数。"""

    def __init__(self, proxies_meta):
        self.stats = {
            item["proxy"]: {
                "latency_ms": item["latency_ms"],
                "country": item.get("country"),
                "uses": 0,
                "failures": 0,
                "net_failures": 0,
                "consecutive_failures": 0,
            }
            for item in proxies_meta
        }

    def pick(self, preferred_country: str | None = None):
        # score 越低越优：优先同国家、低网络失败、低连续失败、低延迟、低使用次数
        best_proxy = None
        best_score = None
        for proxy, s in self.stats.items():
            country_penalty = 0
            if preferred_country:
                if s.get("country") == preferred_country:
                    country_penalty = -6
                elif s.get("country"):
                    country_penalty = 4
                else:
                    country_penalty = 2
            score = (
                country_penalty
                +
                s["net_failures"] * 10
                + s["consecutive_failures"] * 8
                + s["failures"] * 3
                + s["uses"] * 0.2
                + s["latency_ms"] / 200.0
            )
            if best_score is None or score < best_score:
                best_score = score
                best_proxy = proxy
        self.stats[best_proxy]["uses"] += 1
        return best_proxy

    def mark_result(self, proxy_url: str, error_type: str | None, is_exception: bool = False):
        s = self.stats.get(proxy_url)
        if not s:
            return
        if is_exception or error_type == "network_error":
            s["failures"] += 1
            s["net_failures"] += 1
            s["consecutive_failures"] += 1
        else:
            s["consecutive_failures"] = 0

    def summary(self):
        return sorted(self.stats.items(), key=lambda x: (x[1]["net_failures"], x[1]["failures"], x[1]["uses"], x[1]["latency_ms"]))


def parse_accounts(filepath):
    accounts = []
    with open(filepath, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if ":" in line:
                parts = line.split(":", 1)
            else:
                parts = line.split(" ", 1)
            if len(parts) == 2:
                email, password = parts[0].strip(), parts[1].strip()
                accounts.append((email, password))
    return accounts


def main():
    args = parse_args()
    accounts_file = args.accounts_file
    edu_suffix_map = load_edu_suffix_map()

    if not args.client_id:
        print("配置错误: 未提供 Client ID，请用 --client-id 或环境变量 OUTLOOK_CLIENT_ID")
        return

    accounts = parse_accounts(accounts_file)
    if not accounts:
        print(f"未读取到账号，请检查文件: {accounts_file}")
        return

    print(f"账号文件: {accounts_file}")

    use_proxy_mode = args.use_proxy or bool(args.fixed_proxy)

    if use_proxy_mode:
        proxies_meta = []
        if args.fixed_proxy:
            fixed = normalize_proxy(args.fixed_proxy) or args.fixed_proxy.strip()
            proxies_meta = [{"proxy": fixed, "latency_ms": 1, "status_code": 200, "checked_at": int(time.time()), "country": None}]
            print(f"使用固定代理: {fixed}\n")
        else:
            if not args.no_cache_read:
                proxies_meta = load_proxy_cache(args.proxy_count, args.cache_ttl_min)
                if proxies_meta:
                    print(
                        f"命中代理缓存: {PROXY_CACHE_FILE} (有效代理 {len(proxies_meta)} 条, TTL {args.cache_ttl_min} 分钟)\n"
                    )

            if not proxies_meta:
                candidates = fetch_proxies(
                    target_count=args.proxy_count,
                    fetch_workers=args.fetch_workers,
                    max_per_source=args.max_per_source,
                )
                if not candidates:
                    print("未获取到候选代理，终止测试")
                    return
                proxies_meta = validate_proxies(
                    candidates,
                    need_count=args.proxy_count,
                    verify_limit=args.proxy_verify_limit,
                    timeout_sec=args.proxy_timeout,
                    workers=args.validate_workers,
                )
                if not proxies_meta:
                    print("候选代理全部不可用，终止测试")
                    return
                if not args.no_cache_write:
                    save_proxy_cache(proxies_meta)
                    print(f"已更新代理缓存: {PROXY_CACHE_FILE}\n")

            annotate_proxy_countries(proxies_meta, args.geo_cache_ttl_hour)
            country_known = sum(1 for x in proxies_meta if x.get("country"))
            print(f"代理国家标注完成: 已识别 {country_known}/{len(proxies_meta)} 条\n")

        rotator = ProxyRotator(proxies_meta)
        print(f"代理模式已启用，使用 {len(proxies_meta)} 条可用代理进行自适应轮询\n")
    else:
        rotator = None
        print("已禁用代理，使用直连模式\n")

    print(f"共 {len(accounts)} 个账号待测试")
    if use_proxy_mode:
        print(f"{'邮箱':<45} {'代理':<24} {'结果':<8} 说明")
        print("-" * 120)
    else:
        print(f"{'邮箱':<45} {'结果':<8} 说明")
        print("-" * 92)

    ok_count = 0
    fail_count = 0
    err_stats = Counter()

    probe = LoginProbe(
        client_id=args.client_id,
        tenant=args.tenant,
        timeout_ms=args.timeout_ms,
        proxy_url=None,
    )

    for email, password in accounts:
        email_country = detect_country_from_email(email, edu_suffix_map)
        proxy_url = rotator.pick(preferred_country=email_country) if rotator else None
        display_proxy = proxy_url.replace("http://", "") if proxy_url else "-"
        probe.set_proxy(proxy_url)

        try:
            result = probe.login(email, password)
            err_type = result.get("error_type", "unknown")
            if rotator:
                rotator.mark_result(proxy_url, err_type, is_exception=False)

            if result["status"] == "success":
                ok_count += 1
                if use_proxy_mode:
                    print(f"{email:<45} {display_proxy:<24} {'✓ 成功':<8} 登录成功")
                else:
                    print(f"{email:<45} {'✓ 成功':<8} 登录成功")
            else:
                fail_count += 1
                err_stats[err_type] += 1
                msg = result.get("message", "").replace("\r", " ").replace("\n", " ")[:60]
                if use_proxy_mode:
                    print(f"{email:<45} {display_proxy:<24} {'✗ 失败':<8} [{err_type}] {msg}")
                else:
                    print(f"{email:<45} {'✗ 失败':<8} [{err_type}] {msg}")

        except Exception as e:
            fail_count += 1
            err_stats["exception"] += 1
            if rotator:
                rotator.mark_result(proxy_url, "network_error", is_exception=True)
            if use_proxy_mode:
                msg = str(e).replace("\r", " ").replace("\n", " ")[:60]
                print(f"{email:<45} {display_proxy:<24} {'✗ 异常':<8} {msg}")
            else:
                msg = str(e).replace("\r", " ").replace("\n", " ")[:60]
                print(f"{email:<45} {'✗ 异常':<8} {msg}")

    if use_proxy_mode:
        print("-" * 120)
    else:
        print("-" * 92)
    print(f"\n总计：成功 {ok_count} / 失败 {fail_count} / 共 {len(accounts)}")
    if err_stats:
        print("失败分类统计:")
        for k, v in sorted(err_stats.items(), key=lambda x: (-x[1], x[0])):
            print(f"- {k}: {v}")
    if rotator:
        print("代理使用统计:")
        for proxy_url, s in rotator.summary():
            show = proxy_url.replace("http://", "")
            print(
                f"- {show} ({s.get('country') or 'NA'}): uses={s['uses']}, net_failures={s['net_failures']}, "
                f"failures={s['failures']}, latency={s['latency_ms']}ms"
            )


if __name__ == "__main__":
    main()
