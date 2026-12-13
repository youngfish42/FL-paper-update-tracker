import sys
import os
import yaml
from loguru import logger
from pathlib import Path
import ezkfg as ez
import urllib.parse
import requests
import hashlib
import json
import time
import random
import re
import difflib


DBLP_SEARCH_RETRY_BASE_SECONDS = 4.0
DBLP_SEARCH_RETRY_CAP_SECONDS = 60.0
DBLP_SEARCH_JITTER_MIN_SECONDS = 0.5
DBLP_SEARCH_JITTER_MAX_SECONDS = 2.5

# Anubis PoW 难度上限（前导零 hex 字符数）。难度 6 约需 1600 万次哈希，
# Python 数十秒可解；更高难度（如 curl UA 触发的 16）在 CPU 上不可行，直接放弃。
ANUBIS_MAX_POW_DIFFICULTY = 6
ANUBIS_PASS_CHALLENGE_PATH = "/.within.website/x/cmd/anubis/api/pass-challenge"
DOI_PATTERN = re.compile(r"^10\.[0-9.]+/[^\s]+$")
DOI_TRAILING_PUNCTUATION = ".,;:)]}>\"'"


def init_log():
    """Initialize loguru log information"""
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except (AttributeError, ValueError):
        pass
    event_logger_format = (
        "<g>{time:YYYY-MM-DD HH:mm:ss}</g> | "
        "<lvl>{level}</lvl> - "
        # "<c><u>{name}</u></c> | "
        "{message}"
    )
    logger.remove()
    logger.add(
        sink=sys.stdout,
        colorize=True,
        level="DEBUG",
        format=event_logger_format,
        diagnose=False,
    )

    return logger


def init_path(cfg):
    cfg["cache_path"] = Path("./../cached")
    cfg["cache_path"].mkdir(parents=True, exist_ok=True)

    return cfg


def init(cfg_path: str):
    cfg = ez.Config().load(cfg_path)
    cfg = init_path(cfg)
    init_log()
    return cfg


def get_item_info(item, key):
    try:
        return item[key]
    except KeyError:
        return ""


def filter_items_by_year(items, current_year):
    """按年份过滤论文列表，只保留近三年及未来一年的数据"""
    min_year = current_year - 3
    max_year = current_year + 1
    filtered = []
    for item in items:
        year_str = item.get("year", "")
        if not year_str:
            continue
        try:
            year = int(year_str)
        except ValueError:
            continue
        # 仅保留在 [current_year-3, current_year+1] 范围内的论文
        if min_year <= year <= max_year:
            filtered.append(item)
    return filtered


def deduplicate_items_by_ee(items):
    """根据 ee 字段对论文列表进行去重，保留第一条记录"""
    seen_ee = set()
    res = []
    for item in items:
        ee = item.get("ee", "")
        # 若 ee 存在且已出现过，则跳过该条记录（视为重复论文）
        if ee and ee in seen_ee:
            continue
        if ee:
            seen_ee.add(ee)
        res.append(item)
    return res


def deduplicate_items_by_title(items):
    """根据 title 字段对论文列表进行去重，保留第一条记录"""
    seen_title = set()
    res = []
    for item in items:
        title = item.get("title", "").strip()
        # 若 title 存在且已出现过，则跳过该条记录（视为重复论文）
        if title and title in seen_title:
            continue
        if title:
            seen_title.add(title)
        res.append(item)
    return res


def get_dblp_items(dblp_data):
    try:
        items = dblp_data["result"]["hits"]["hit"]
    except KeyError:
        items = []

    # item{'author', 'title', 'venue', 'year', 'type', 'access', 'key', 'doi', 'ee', 'url'}
    res_items = []

    for item in items:
        res_item = {}
        # format author
        authors = get_item_info(item["info"], "authors")
        try:
            authors = [author["text"] for author in authors["author"]]
        except TypeError:
            if "author" not in authors:
                continue
            if "text" not in authors["author"]:
                continue

            authors = [authors["author"]["text"]]

        # logger.info(f"authors: {authors}")

        res_item["author"] = ", ".join(authors)
        needed_keys = [
            "title",
            "venue",
            "year",
            "type",
            "access",
            "key",
            "doi",
            "ee",
            "url",
            "abstract",
        ]
        for key in needed_keys:
            key_temp = get_item_info(item["info"], key)
            res_item[key] = key_temp if key_temp else ""

        res_items.append(res_item)

    return res_items


def get_topic_short_name(topic):
    """提取 PaperVault venue，兼容旧 DBLP topic。"""
    if topic.startswith("papervault:"):
        return topic.rsplit(":", 1)[-1]
    string_topic = urllib.parse.unquote(topic)
    name_topic = string_topic.split(":")[-2]
    return name_topic.split("/")[-1]


def format_title_topics(topics, max_len=80):
    """将 topic 列表格式化为标题字符串，超长时自动截断为 'a, b, c 等N个'"""
    if not topics:
        return ""
    full = ", ".join(topics)
    if len(full) <= max_len:
        return full
    # 从后往前尝试去掉一些 topic，确保加上"等N个"后不超长度
    for i in range(len(topics) - 1, 0, -1):
        prefix = ", ".join(topics[:i])
        suffix = f"等{len(topics) - i}个"
        candidate = f"{prefix} {suffix}"
        if len(candidate) <= max_len:
            return candidate
    # 如果连第一个 topic + 等N个 都太长
    return f"{topics[0]} 等{len(topics) - 1}个"


def extract_github_links(text: str) -> str:
    """从文本中提取 GitHub 仓库链接，返回第一个匹配的 URL（清理尾部标点后）。

    匹配规则：标准 github.com/user/repo 格式，去除末尾常见标点符号。
    若未匹配到则返回空字符串。
    """
    if not text:
        return ""
    # 匹配 https://github.com/<user>/<repo> 格式（允许后续跟 #fragment 或 /path）
    pattern = re.compile(r"https?://github\.com/[A-Za-z0-9_.\-]+/[A-Za-z0-9_.\-]+(?:/[^\s\)\]\}>\"'`]*)?")
    matches = pattern.findall(text)
    if not matches:
        return ""
    url = matches[0]
    # 清理尾部常见标点
    url = url.rstrip(".,;:'\")]}>")
    return url


FL_PAPERS_URL = "https://github.com/youngfish42/FL-paper-update-tracker/blob/main/FL-Papers.md"
TOPIC_VENUE_NAME_MAP = {
    "alt": "ALT",
    "ai": "AI",
    "ml": "Machine Learning",
    "jmlr": "JMLR",
    "pami": "TPAMI",
    "sp": "S&P",
    "uss": "USENIX Security",
    "mm": "MM",
    "ijcv": "IJCV",
    "NAACL-HLT": "NAACL",
    "sigmod": "SIGMOD",
    "pvldb": "VLDB",
    "MobiCom": "MOBICOM",
    "eurosys": "EuroSys",
    "tpds": "TPDS",
    "tocs": "TOCS",
    "tos": "TOS",
    "tcad": "TCAD",
    "tc": "TC",
    "icse": "ICSE",
    "focs": "FOCS",
    "stoc": "STOC",
    "NIPS": "NeurIPS",
    "MLJ": "Machine Learning",
    "SP": "S&P",
    "USS": "USENIX Security",
    "EUROSYS": "EuroSys",
    "MLSYS": "MLSys",
}


def get_archive_venue_name(topic):
    short_name = get_topic_short_name(topic)
    return TOPIC_VENUE_NAME_MAP.get(short_name, short_name)


def get_github_anchor(title):
    return re.sub(r"[^\w\s-]", "", title).strip().lower().replace(" ", "-")


ARCHIVE_VENUE_ANCHOR_OVERRIDES = {
    "Machine Learning": "machine-learning-1",
}


def get_msg(items, topic, aggregated=False):
    if aggregated:
        venue_name = get_archive_venue_name(topic)
        anchor = ARCHIVE_VENUE_ANCHOR_OVERRIDES.get(venue_name, get_github_anchor(venue_name))
        return f"## [{venue_name}]({FL_PAPERS_URL}#{anchor}) [+{len(items)}]\n\n"

    # 将 URL 编码的 topic 转回可读字符串
    string_topic = urllib.parse.unquote(topic)
    if topic.startswith("papervault:"):
        name_topic = get_topic_short_name(topic)
        topic_url = "https://huggingface.co/datasets/youngfish42/PaperVault"
    else:
        # 提取 topic 名称（取倒数第二个冒号分隔的部分）
        name_topic = string_topic.split(":")[-2]
        topic_url = f"https://dblp.org/search?q={topic}"

    # 输出 topic 名称及新增条目数，如 "TopicName [+5]"
    msg = f"## [{name_topic}]({topic_url}) [+{len(items)}]\n\n"

    for item in items:
        ee = item.get("ee", "").strip()
        related_code = item.get("related_code", "").strip()
        if ee:
            # 格式：- title. [PUB](ee超链接)  [CODE](github超链接)
            if related_code:
                msg += f"- {item['title']}. [[PUB]({ee})] [[CODE]({related_code})]\n"
            else:
                msg += f"- {item['title']}. [[PUB]({ee})]\n"
        else:
            msg += f"- {item['title']}.\n"
    msg += "\n"

    return msg


def build_issue_message(topic_order, topic_new_items, topic_first_topic, max_chars=60000):
    """生成仅含归档 venue 链接和新增数量的 Issue 正文。"""
    msg = "".join(
        get_msg(topic_new_items[name], topic_first_topic[name], aggregated=True)
        for name in topic_order
    )
    if len(msg) > max_chars:
        raise ValueError(f"Issue message exceeds max_chars={max_chars} ({len(msg)} chars)")
    return msg


def _parse_retry_after_seconds(retry_after_value):
    """解析 Retry-After 头（秒），失败则返回 None。"""
    if not retry_after_value:
        return None
    try:
        wait_seconds = float(retry_after_value)
    except (TypeError, ValueError):
        return None
    return wait_seconds if wait_seconds > 0 else None


def _compute_backoff_seconds(attempt: int, base: float = 2.5, cap: float = 90.0, jitter_ratio: float = 0.3):
    """计算指数退避时长（秒），带轻微随机抖动。

    这里的 attempt 是从 1 开始的重试序号：等待序列为
    base, 2*base, 4*base, 8*base ...，直到 cap 为止。
    """
    exp_wait = min(cap, base * (2 ** max(0, attempt - 1)))
    jitter = exp_wait * jitter_ratio * random.random()
    return min(cap, exp_wait + jitter)


def _sleep_for_retry(source: str, attempt: int, response=None, base: float = 2.5, cap: float = 90.0):
    """统一退避等待：优先 Retry-After，否则指数退避+抖动。"""
    retry_after = None
    if response is not None:
        retry_after = _parse_retry_after_seconds(response.headers.get("Retry-After"))
    if retry_after is not None:
        wait = min(cap, retry_after)
    else:
        wait = _compute_backoff_seconds(attempt, base=base, cap=cap)
    wait = max(wait, 1.0)
    logger.warning(f"{source} retry backoff: waiting {wait:.1f}s (attempt {attempt})")
    time.sleep(wait)
    return wait


_ANUBIS_CHALLENGE_RE = re.compile(
    r'<script\s+id="anubis_challenge"[^>]*>(.*?)</script>', re.DOTALL
)
_ANUBIS_BASE_PREFIX_RE = re.compile(
    r'<script\s+id="anubis_base_prefix"[^>]*>(.*?)</script>', re.DOTALL
)
_ANUBIS_META_REFRESH_RE = re.compile(
    r'<meta\s+http-equiv="refresh"\s+content="(\d+)\s*;\s*url=([^"]+)"', re.IGNORECASE
)

# 共享 Session：Anubis 通过后设置的 auth cookie（JWT，约 1 小时有效）会保存在其中，
# 后续所有 dblp.org 请求复用；cookie 过期后再次遇到挑战页时自动重新求解。
_DBLP_SESSION = requests.Session()
_DBLP_SESSION.headers.update({
    "User-Agent": "FL-paper-update-tracker/1.0 (research bot)",
})
_DBLP_CONTACT_EMAIL = ""


def _get_dblp_session(contact_email: str = "") -> requests.Session:
    """返回共享的 DBLP Session，并按需更新 User-Agent 中的联系邮箱。"""
    global _DBLP_CONTACT_EMAIL
    if contact_email and contact_email != _DBLP_CONTACT_EMAIL:
        _DBLP_CONTACT_EMAIL = contact_email
        _DBLP_SESSION.headers.update({
            "User-Agent": f"FL-paper-update-tracker/1.0 (research bot; mailto:{contact_email})",
        })
    return _DBLP_SESSION


def _is_anubis_challenge(resp) -> bool:
    """判断响应是否为 Anubis 反爬挑战页（HTTP 200 + HTML，而非目标 JSON/XML）。"""
    content_type = (resp.headers.get("Content-Type") or "").lower()
    if "text/html" not in content_type:
        return False
    text = resp.text
    return "anubis_challenge" in text or "Making sure you" in text


def _solve_anubis_pow(random_data: str, difficulty: int):
    """求解 Anubis fast/slow PoW：找 nonce 使 sha256(randomData+str(nonce)) 的
    hex 摘要具有 difficulty 个前导零字符。返回 (hash_hex, nonce, elapsed_ms)，
    难度超过上限时返回 None。"""
    if difficulty > ANUBIS_MAX_POW_DIFFICULTY:
        logger.error(
            f"Anubis PoW difficulty {difficulty} exceeds cap {ANUBIS_MAX_POW_DIFFICULTY}, giving up"
        )
        return None
    target = "0" * difficulty
    start = time.time()
    nonce = 0
    while True:
        digest = hashlib.sha256((random_data + str(nonce)).encode()).hexdigest()
        if digest.startswith(target):
            return digest, nonce, (time.time() - start) * 1000
        nonce += 1


def _solve_anubis_challenge(resp, url: str, session=None) -> bool:
    """尝试通过 Anubis 挑战，成功后 auth cookie 存入 session，后续请求即被放行。

    支持两种挑战算法（对应 Anubis v1.27 服务端校验逻辑）：
    - metarefresh：等待 difficulty*0.8s（服务端按 issuedAt 校验等待时长），
      然后携带 id + challenge(randomData) + redir 调 pass-challenge。
    - fast/slow：SHA-256 PoW，携带 id + response + nonce + elapsedTime + redir。
    若页面未内嵌 anubis_challenge JSON，则回退解析 meta refresh / Refresh 头。

    Returns:
        True 表示挑战已通过（可重试原请求），False 表示失败。
    """
    session = session or _DBLP_SESSION
    text = resp.text

    challenge_payload = None
    m = _ANUBIS_CHALLENGE_RE.search(text)
    if m:
        try:
            challenge_payload = json.loads(m.group(1))
        except (json.JSONDecodeError, ValueError) as e:
            logger.warning(f"Anubis: failed to parse challenge JSON: {e}")
            return False

    base_prefix = ""
    m = _ANUBIS_BASE_PREFIX_RE.search(text)
    if m:
        try:
            base_prefix = json.loads(m.group(1)) or ""
        except (json.JSONDecodeError, ValueError):
            base_prefix = ""
    origin = urllib.parse.urlsplit(resp.url)
    pass_url = f"{origin.scheme}://{origin.netloc}{base_prefix}{ANUBIS_PASS_CHALLENGE_PATH}"

    if challenge_payload is None:
        # 回退：meta refresh 页面未内嵌 JSON，直接跟随 refresh URL
        meta = _ANUBIS_META_REFRESH_RE.search(text)
        refresh_url = None
        wait_seconds = 1.0
        if meta:
            wait_seconds = float(meta.group(1)) + 0.5
            refresh_url = urllib.parse.urljoin(resp.url, meta.group(2).replace("&amp;", "&"))
        elif resp.headers.get("Refresh"):
            parts = resp.headers["Refresh"].split(";url=", 1)
            if len(parts) == 2:
                try:
                    wait_seconds = float(parts[0].strip()) + 0.5
                except ValueError:
                    pass
                refresh_url = urllib.parse.urljoin(resp.url, parts[1].strip())
        if not refresh_url:
            logger.warning("Anubis: no challenge JSON and no meta refresh found, cannot solve")
            return False
        logger.info(f"Anubis: following meta refresh after {wait_seconds:.1f}s")
        time.sleep(wait_seconds)
        r = session.get(refresh_url, timeout=30, allow_redirects=False)
        return r.status_code in (301, 302, 303)

    rules = challenge_payload.get("rules", {}) or {}
    challenge = challenge_payload.get("challenge", {}) or {}
    algorithm = rules.get("algorithm", "")
    difficulty = int(challenge.get("difficulty", rules.get("difficulty", 0)) or 0)
    challenge_id = challenge.get("id", "")
    random_data = challenge.get("randomData", "")
    if not challenge_id:
        logger.warning("Anubis: challenge JSON missing id")
        return False

    params = {"id": challenge_id, "redir": url}
    if algorithm == "metarefresh":
        wait_seconds = difficulty * 0.8 + 0.5
        logger.info(f"Anubis: metarefresh challenge (difficulty {difficulty}), waiting {wait_seconds:.1f}s")
        time.sleep(wait_seconds)
        params["challenge"] = random_data
    elif algorithm in ("fast", "slow"):
        logger.info(f"Anubis: {algorithm} PoW challenge (difficulty {difficulty})")
        solved = _solve_anubis_pow(random_data, difficulty)
        if solved is None:
            return False
        digest, nonce, elapsed_ms = solved
        logger.info(f"Anubis: PoW solved in {elapsed_ms:.0f}ms (nonce={nonce})")
        params.update({"response": digest, "nonce": nonce, "elapsedTime": f"{elapsed_ms:.0f}"})
    else:
        logger.warning(f"Anubis: unknown challenge algorithm '{algorithm}', cannot solve")
        return False

    r = session.get(pass_url, params=params, timeout=30, allow_redirects=False)
    if r.status_code in (301, 302, 303):
        logger.info("Anubis: challenge passed, auth cookie stored")
        return True
    logger.warning(f"Anubis: pass-challenge returned HTTP {r.status_code}")
    return False


def _dblp_get(url: str, timeout: int = 15, max_challenge_retries: int = 3,
              contact_email: str = "", **kwargs):
    """请求 DBLP URL，自动识别并求解 Anubis 反爬挑战。

    返回 (response, solved_challenge)。response 为最终响应（可能仍是挑战页，
    表示求解失败，调用方应视为请求失败）；solved_challenge 表示本次是否经历过挑战。
    """
    session = _get_dblp_session(contact_email)
    solved = False
    resp = session.get(url, timeout=timeout, **kwargs)
    for _ in range(max_challenge_retries):
        if not _is_anubis_challenge(resp):
            return resp, solved
        logger.warning(f"Anubis challenge detected for {url}, attempting to solve...")
        if not _solve_anubis_challenge(resp, url, session=session):
            return resp, solved
        solved = True
        resp = session.get(url, timeout=timeout, **kwargs)
    return resp, solved


def request_data(url, retry=4, sleep_time=6.0, timeout=15, contact_email=""):
    """请求 DBLP 数据，带限速与更严格退避重试。

    Args:
        url: DBLP 请求 URL。
        retry: 失败后的额外重试次数（总尝试次数 = retry + 1）。
        sleep_time: 每次请求前的基础等待秒数（会叠加随机抖动）。
        timeout: 单次请求超时时间（秒）。
        contact_email: 用于 DBLP 请求 User-Agent 的联系邮箱（可选）。
    """
    max_attempts = retry + 1
    for attempt in range(1, max_attempts + 1):
        try:
            # DBLP 主流程查询：基础间隔 + 轻微抖动，降低突发请求概率
            time.sleep(sleep_time + random.uniform(DBLP_SEARCH_JITTER_MIN_SECONDS, DBLP_SEARCH_JITTER_MAX_SECONDS))
            response, _ = _dblp_get(url, timeout=timeout, contact_email=contact_email)
            if response.status_code == 429:
                _sleep_for_retry(
                    "DBLP search API rate limited",
                    attempt,
                    response=response,
                    base=DBLP_SEARCH_RETRY_BASE_SECONDS,
                    cap=DBLP_SEARCH_RETRY_CAP_SECONDS,
                )
                continue
            response.raise_for_status()
            # 200 但非 JSON（如仍未通过的 Anubis HTML 挑战页）：重试无意义，快速失败
            content_type = (response.headers.get("Content-Type") or "").lower()
            if "json" not in content_type:
                logger.error(
                    f"DBLP returned non-JSON response (content-type: {content_type}), giving up on {url}"
                )
                return None
            return response.json()
        except Exception as e:
            logger.error(f"Exception: {e}")
            if attempt < max_attempts:
                logger.info(f"retrying {url}")
                _sleep_for_retry(
                    "DBLP search API failure",
                    attempt,
                    base=DBLP_SEARCH_RETRY_BASE_SECONDS,
                    cap=DBLP_SEARCH_RETRY_CAP_SECONDS,
                )
                continue
            logger.error(f"Failed to request {url}")
            return None

def _rate_limited_request(url, last_request_time, min_interval=1.0, timeout=10, jitter=0.2, **kwargs):
    """发送限速 HTTP 请求，确保两次请求间隔至少 min_interval 秒。

    Args:
        url: 请求 URL。
        last_request_time: 上一次请求完成时间戳（秒）。
        min_interval: 最小请求间隔（秒）。
        timeout: 单次请求超时时间（秒）。
        jitter: 额外随机等待上限（秒），用于分散请求峰值。
        **kwargs: 透传给 requests.get 的参数（headers/params 等）。

    Returns:
        (response, new_last_request_time)
    """
    now = time.time()
    elapsed = now - last_request_time
    wait = max(0.0, min_interval - elapsed)
    if wait > 0:
        time.sleep(wait + random.uniform(0.0, jitter))
    resp = requests.get(url, timeout=timeout, **kwargs)
    return resp, time.time()


def clean_abstract(text: str) -> str:
    """清洗 abstract 文本：去除 XML 标签、合并不合理换行、压缩空白。"""
    if not text:
        return ""
    # 去除 Crossref 残留的 XML 标签（保留标签内文本）
    text = re.sub(r"<jats:p>(.*?)</jats:p>", r"\1", text, flags=re.DOTALL)
    text = re.sub(r"<[^>]+>", "", text)
    # 去除首尾空白
    text = text.strip()
    # 处理连字符换行（hyphenated line break）
    text = re.sub(r"-\n\s*", "", text)
    text = re.sub(r"-\r\n\s*", "", text)
    # 合并句子内硬换行：换行后下一行以小写字母或数字开头
    text = re.sub(r"\n\s*([a-z0-9])", r" \1", text)
    text = re.sub(r"\r\n\s*([a-z0-9])", r" \1", text)
    # 将连续空白（含制表符、换行）替换为单个空格
    text = re.sub(r"[\s\t]+", " ", text)
    return text.strip()


def is_title_match(api_title: str, paper_title: str, threshold: float = 0.70) -> bool:
    """基于标题模糊匹配的二次验证。

    先进行包含检测（去除标点后一个标题是否包含另一个），
    若不通过则回退到 difflib 相似度比对。
    """
    if not api_title or not paper_title:
        return False
    # 规范化：小写并去除标点/空白，保留 Unicode 词字符（字母数字及下划线）
    norm = lambda t: re.sub(r"[^\w]+", "", t.strip().lower(), flags=re.UNICODE)
    n_api = norm(api_title)
    n_paper = norm(paper_title)
    # 若规范化后为空，无法进行可靠匹配（避免 "" in "" 误判）
    if not n_api or not n_paper:
        return False
    # 包含检测：允许大小写、标点、副标题差异
    if n_api in n_paper or n_paper in n_api:
        return True
    # 回退到相似度阈值
    ratio = difflib.SequenceMatcher(None, n_api, n_paper).ratio()
    return ratio >= threshold


def _fetch_crossref_abstract(doi: str, last_request_time: float, min_interval: float = 1.0, max_retries: int = 3, contact_email: str = ""):
    """通过 Crossref 获取 abstract，返回 (abstract_or_None, api_title_or_None, last_request_time)。"""
    url = f"https://api.crossref.org/works/{doi}"
    agent = f"FL-paper-update-tracker/1.0 (mailto:{contact_email})" if contact_email else "FL-paper-update-tracker/1.0"
    headers = {"User-Agent": agent}
    for attempt in range(1, max_retries + 1):
        try:
            resp, last_request_time = _rate_limited_request(
                url, last_request_time, min_interval=min_interval, timeout=10, headers=headers
            )
            if resp.status_code in (404, 403):
                return None, None, last_request_time
            if resp.status_code == 429:
                _sleep_for_retry("Rate limited (Crossref)", attempt, response=resp)
                continue
            resp.raise_for_status()
            data = resp.json()
            item = data.get("message", {})
            # 提取返回的标题（Crossref 的 title 通常为列表）
            raw_title = item.get("title")
            if isinstance(raw_title, list) and raw_title:
                api_title = str(raw_title[0]).strip() or None
            elif raw_title:
                api_title = str(raw_title).strip() or None
            else:
                api_title = None
            abstract = item.get("abstract")
            if abstract and isinstance(abstract, str):
                cleaned = clean_abstract(abstract)
                if cleaned:
                    return cleaned, api_title, last_request_time
            return None, api_title, last_request_time
        except requests.exceptions.Timeout:
            logger.warning(f"Crossref timeout for {doi}, attempt {attempt}")
            if attempt < max_retries:
                _sleep_for_retry("Crossref timeout", attempt)
        except Exception as e:
            logger.warning(f"Crossref attempt {attempt} failed for {doi}: {e}")
            if attempt < max_retries:
                _sleep_for_retry("Crossref failure", attempt)
    return None, None, last_request_time


def _fetch_semantic_scholar_abstract(doi: str, last_request_time: float, min_interval: float = 1.0, max_retries: int = 3):
    """通过 Semantic Scholar 获取 abstract，返回 (abstract_or_None, api_title_or_None, last_request_time)。"""
    url = f"https://api.semanticscholar.org/graph/v1/paper/DOI:{doi}"
    params = {"fields": "abstract,title"}
    for attempt in range(1, max_retries + 1):
        try:
            resp, last_request_time = _rate_limited_request(
                url, last_request_time, min_interval=min_interval, timeout=10, params=params
            )
            if resp.status_code in (404, 403):
                return None, None, last_request_time
            if resp.status_code == 429:
                _sleep_for_retry("Rate limited (SS)", attempt, response=resp)
                continue
            resp.raise_for_status()
            data = resp.json()
            api_title = data.get("title")
            if api_title:
                api_title = str(api_title).strip() or None
            abstract = data.get("abstract")
            if abstract and abstract.strip():
                return clean_abstract(abstract), api_title, last_request_time
            return None, api_title, last_request_time
        except requests.exceptions.Timeout:
            logger.warning(f"SS timeout for {doi}, attempt {attempt}")
            if attempt < max_retries:
                _sleep_for_retry("SS timeout", attempt)
        except Exception as e:
            logger.warning(f"SS attempt {attempt} failed for {doi}: {e}")
            if attempt < max_retries:
                _sleep_for_retry("SS failure", attempt)
    return None, None, last_request_time


def _fetch_arxiv_abstract(title: str, last_request_time: float, min_interval: float = 1.0, max_retries: int = 3):
    """通过 arXiv API 获取 abstract，返回 (abstract_or_None, api_title_or_None, last_request_time)。"""
    import xml.etree.ElementTree as ET

    # arXiv API 建议至少 3 秒间隔
    effective_interval = max(min_interval, 3.0)
    encoded_title = urllib.parse.quote(title)
    url = f"http://export.arxiv.org/api/query?search_query=ti:{encoded_title}&max_results=1"
    ns = {"atom": "http://www.w3.org/2005/Atom"}

    for attempt in range(1, max_retries + 1):
        try:
            resp, last_request_time = _rate_limited_request(
                url, last_request_time, min_interval=effective_interval, timeout=10
            )
            if resp.status_code in (404, 403):
                return None, None, last_request_time
            if resp.status_code == 429:
                _sleep_for_retry("Rate limited (arXiv)", attempt, response=resp)
                continue
            resp.raise_for_status()

            root = ET.fromstring(resp.text)
            entry = root.find("atom:entry", ns)
            if entry is None:
                return None, None, last_request_time

            api_title = None
            title_elem = entry.find("atom:title", ns)
            if title_elem is not None and title_elem.text:
                api_title = title_elem.text.strip()

            abstract = None
            summary_elem = entry.find("atom:summary", ns)
            if summary_elem is not None and summary_elem.text:
                cleaned = clean_abstract(summary_elem.text)
                if cleaned:
                    abstract = cleaned

            return abstract, api_title, last_request_time
        except requests.exceptions.Timeout:
            logger.warning(f"arXiv timeout for title '{title[:60]}...', attempt {attempt}")
            if attempt < max_retries:
                _sleep_for_retry("arXiv timeout", attempt)
        except Exception as e:
            logger.warning(f"arXiv attempt {attempt} failed for title '{title[:60]}...': {e}")
            if attempt < max_retries:
                _sleep_for_retry("arXiv failure", attempt)
    return None, None, last_request_time


def _reconstruct_abstract_from_inverted_index(inverted_index):
    """将 OpenAlex 的 abstract_inverted_index 重建为普通文本字符串。

    OpenAlex 的 abstract_inverted_index 格式为 {word: [position1, position2, ...]}。
    按位置还原后单词间以空格分隔。
    """
    if not isinstance(inverted_index, dict) or not inverted_index:
        return None
    try:
        max_pos = max(max(positions) for positions in inverted_index.values() if positions)
        words = [""] * (max_pos + 1)
        for word, positions in inverted_index.items():
            for pos in positions:
                if 0 <= pos <= max_pos:
                    words[pos] = word
        abstract = " ".join(words)
        return abstract if abstract.strip() else None
    except Exception:
        return None


def _fetch_openalex_abstract(doi: str, last_request_time: float, min_interval: float = 1.0, max_retries: int = 3, contact_email: str = ""):
    """通过 OpenAlex API 获取 abstract，返回 (abstract_or_None, api_title_or_None, last_request_time)。

    OpenAlex 的 abstract 以 abstract_inverted_index 形式返回，需要重建为文本。
    参考: https://docs.openalex.org/
    """
    mailto_param = f"&mailto={urllib.parse.quote(contact_email)}" if contact_email else ""
    url = f"https://api.openalex.org/works/doi:{doi}?select=display_name,abstract_inverted_index{mailto_param}"

    for attempt in range(1, max_retries + 1):
        try:
            resp, last_request_time = _rate_limited_request(
                url, last_request_time, min_interval=min_interval, timeout=10
            )
            if resp.status_code in (404, 403):
                return None, None, last_request_time
            if resp.status_code == 429:
                _sleep_for_retry("Rate limited (OpenAlex)", attempt, response=resp)
                continue
            resp.raise_for_status()
            data = resp.json()

            api_title = data.get("display_name")
            if api_title:
                api_title = str(api_title).strip() or None

            inverted_index = data.get("abstract_inverted_index")
            abstract = None
            if inverted_index:
                reconstructed = _reconstruct_abstract_from_inverted_index(inverted_index)
                if reconstructed:
                    cleaned = clean_abstract(reconstructed)
                    if cleaned:
                        abstract = cleaned

            return abstract, api_title, last_request_time
        except requests.exceptions.Timeout:
            logger.warning(f"OpenAlex timeout for {doi}, attempt {attempt}")
            if attempt < max_retries:
                _sleep_for_retry("OpenAlex timeout", attempt)
        except Exception as e:
            logger.warning(f"OpenAlex attempt {attempt} failed for {doi}: {e}")
            if attempt < max_retries:
                _sleep_for_retry("OpenAlex failure", attempt)
    return None, None, last_request_time


OPENREVIEW_FORUM_ID_RE = re.compile(r"(?:forum|pdf)\?id=([A-Za-z0-9_\-]+)")


def _extract_openreview_forum_id(url: str) -> str:
    """从 openreview.net 链接（forum?id=XXX 或 pdf?id=XXX）中提取 forum id。"""
    if not url:
        return ""
    match = OPENREVIEW_FORUM_ID_RE.search(url)
    return match.group(1) if match else ""


def _or_field(content, key):
    """提取 OpenReview note.content 中的字段，兼容 v1 平铺与 v2 {"value": ...} 两种结构。

    - v1 (api.openreview.net):  content = {"abstract": "...", "title": "..."}
    - v2 (api2.openreview.net): content = {"abstract": {"value": "..."}, ...}
    若 key 缺失则返回 None。
    """
    if not isinstance(content, dict):
        return None
    val = content.get(key)
    if isinstance(val, dict) and "value" in val:
        return val.get("value")
    return val


def _fetch_openreview_abstract_single(forum_id: str, last_request_time: float,
                                      min_interval: float = 0.5, max_retries: int = 3):
    """单条获取 OpenReview abstract，先试 v2 端点，失败再回退 v1。

    Returns: (abstract_or_None, last_request_time)
    """
    if not forum_id:
        return None, last_request_time
    for api_root in ("https://api2.openreview.net", "https://api.openreview.net"):
        url = f"{api_root}/notes?forum={forum_id}"
        for attempt in range(1, max_retries + 1):
            try:
                resp, last_request_time = _rate_limited_request(
                    url, last_request_time, min_interval=min_interval, timeout=15
                )
                if resp.status_code in (404, 403):
                    break  # 本端点确认无此条，跳到下一个端点
                if resp.status_code == 429:
                    _sleep_for_retry("Rate limited (OpenReview)", attempt, response=resp)
                    continue
                resp.raise_for_status()
                notes = resp.json().get("notes", []) or []
                for note in notes:
                    abs_val = _or_field(note.get("content", {}) or {}, "abstract")
                    if isinstance(abs_val, str) and abs_val.strip():
                        return clean_abstract(abs_val), last_request_time
                break  # 当前端点返回成功但无 abstract，去下一个端点
            except requests.exceptions.Timeout:
                logger.warning(f"OpenReview timeout for {forum_id} @ {api_root}, attempt {attempt}")
                if attempt < max_retries:
                    _sleep_for_retry("OpenReview timeout", attempt)
            except Exception as e:
                logger.warning(f"OpenReview attempt {attempt} failed for {forum_id} @ {api_root}: {e}")
                if attempt < max_retries:
                    _sleep_for_retry("OpenReview failure", attempt)
    return None, last_request_time


def _batch_fetch_openreview_abstracts(forum_ids, min_interval: float = 0.5,
                                      chunk: int = 100, max_retries: int = 3,
                                      enable_single_fallback: bool = True):
    """批量获取 OpenReview abstract。

    OpenReview v2 (`api2.openreview.net/notes?ids=A,B,C`) 支持一次拉取多个 note，
    单批建议 ≤100 个（URL 长度限制）。对 v2 仍未拿到的 id，再走 v1/v2 单条兜底。

    Args:
        forum_ids: forum id 列表（可能包含重复，已去重）。
        min_interval: 两次请求最小间隔（秒）。
        chunk: 单次批量大小（默认 100）。
        max_retries: 单批最大重试次数。
        enable_single_fallback: 是否在 v2 批量后启用 v1/v2 单条兜底，默认 True。
            设为 False 可避免在 OpenReview-only 场景中触发限速。

    Returns:
        dict[forum_id] -> abstract（空串表示未拿到）。

    Notes:
        OpenReview 中 forum_id 通常等于主 note.id，但理论上一个 forum 可包含多个
        note。批量阶段同时把结果写入 note.id 与 note.forum 两个 key，避免 schema
        微调时键不一致导致全部判 miss。
    """
    result = {fid: "" for fid in dict.fromkeys(forum_ids) if fid}
    if not result:
        return result

    pending = list(result.keys())
    last_request_time = 0.0

    # 阶段 1：v2 批量
    for i in range(0, len(pending), chunk):
        batch = pending[i:i + chunk]
        ids_param = ",".join(batch)
        url = f"https://api2.openreview.net/notes?ids={ids_param}"
        for attempt in range(1, max_retries + 1):
            try:
                resp, last_request_time = _rate_limited_request(
                    url, last_request_time, min_interval=min_interval, timeout=30
                )
                if resp.status_code == 429:
                    _sleep_for_retry("Rate limited (OpenReview batch)", attempt, response=resp)
                    continue
                if resp.status_code != 200:
                    break
                notes = resp.json().get("notes", []) or []
                for note in notes:
                    nid = note.get("id")
                    forum = note.get("forum") or nid
                    abs_val = _or_field(note.get("content", {}) or {}, "abstract")
                    if not isinstance(abs_val, str) or not abs_val.strip():
                        continue
                    cleaned = clean_abstract(abs_val)
                    # 双 key 对齐：note.id 与 note.forum 都尝试落键，避免 schema
                    # 偏差导致 result[fid] 始终为空。
                    for k in {nid, forum}:
                        if k and k in result:
                            result[k] = cleaned
                break
            except requests.exceptions.Timeout:
                logger.warning(f"OpenReview batch timeout (chunk {i}), attempt {attempt}")
                if attempt < max_retries:
                    _sleep_for_retry("OpenReview batch timeout", attempt)
            except Exception as e:
                logger.warning(f"OpenReview batch attempt {attempt} failed: {e}")
                if attempt < max_retries:
                    _sleep_for_retry("OpenReview batch failure", attempt)

    if not enable_single_fallback:
        return result

    # 阶段 2：对仍空的 id 走 v1/v2 单条兜底；复用阶段 1 的 last_request_time，
    # 防止紧接着的第一次单条请求不等待直接打爆 OpenReview。
    missing = [fid for fid, abs_ in result.items() if not abs_]
    if missing:
        logger.info(f"OpenReview batch missed {len(missing)} abstracts; falling back to single-note API.")
    last_single = last_request_time
    for fid in missing:
        abs_, last_single = _fetch_openreview_abstract_single(
            fid, last_single, min_interval=min_interval, max_retries=max_retries
        )
        if abs_:
            result[fid] = abs_

    return result


def _prefill_openreview_abstracts(papers, min_interval: float = 0.5, chunk: int = 100,
                                  max_retries: int = 3,
                                  enable_single_fallback: bool = True):
    """在通用 abstract 抓取前，先用 OpenReview API 批量预填 ee 指向 openreview.net 的论文。

    OpenReview 是 ICLR / NeurIPS 等会议论文最权威的摘要来源，命中率远高于
    Crossref / Semantic Scholar / arXiv / OpenAlex。先批量预填可大幅减少后续兜底调用。

    Args:
        papers: 论文 dict 列表（原地修改）。
        min_interval: OpenReview API 调用最小间隔（秒）。
        chunk: v2 批量请求单批大小。
        max_retries: 单批最大重试次数。
        enable_single_fallback: 是否在 v2 批量后启用 v1/v2 单条兜底，默认 True。

    Returns:
        (filled_count, attempted_count)
    """
    # 收集待预填条目：ee 指向 openreview.net 且尚无 abstract
    targets = []  # [(paper, forum_id), ...]
    for paper in papers:
        ee = (paper.get("ee") or "").strip()
        if "openreview.net" not in ee:
            continue
        if (paper.get("abstract") or "").strip():
            continue
        fid = _extract_openreview_forum_id(ee)
        if not fid:
            continue
        targets.append((paper, fid))

    if not targets:
        return 0, 0

    forum_ids = [fid for _, fid in targets]
    logger.info(f"OpenReview prefill: {len(forum_ids)} papers (chunk={chunk})")
    abs_map = _batch_fetch_openreview_abstracts(
        forum_ids, min_interval=min_interval, chunk=chunk, max_retries=max_retries,
        enable_single_fallback=enable_single_fallback,
    )

    filled = 0
    for paper, fid in targets:
        abs_ = (abs_map.get(fid) or "").strip()
        if not abs_ or len(abs_) < 5:
            continue
        paper["abstract"] = abs_
        related = extract_github_links(abs_)
        paper["related_code"] = related
        if related:
            logger.info(f"  -> OpenReview prefill OK + code link: {fid}")
        filled += 1
    logger.info(f"OpenReview prefill done: filled {filled}/{len(targets)} via api2.openreview.net")
    return filled, len(targets)


def fetch_abstract_for_papers(papers, sleep_sec=2.0, max_retries=4, contact_email=""):
    """为论文列表批量获取 abstract。

    Args:
        papers: 论文 dict 列表，每个 dict 应包含 doi、title 等字段。
        sleep_sec: 两次请求之间的最小间隔（秒），默认 2.0（从 1.0 提升以降低限速风险）。
        max_retries: 每个 API 的最大重试次数。
        contact_email: 用于 Crossref User-Agent 的联系邮箱（可选）。

    Returns:
        传入的 papers 列表（原地修改，为每个 dict 添加/更新 abstract 字段）。

    Notes:
        OpenReview 来源（ee 指向 openreview.net）的论文会先走 OpenReview v2 批量 API
        预填 abstract，命中率高且成本极低；未命中再走 Crossref → Semantic Scholar →
        arXiv → OpenAlex 四级兜底链。
    """
    # 阶段 0：OpenReview 批量预填（ICLR/NeurIPS 等会议命中率最高）
    try:
        _prefill_openreview_abstracts(papers, min_interval=0.5, chunk=100, max_retries=3)
    except Exception as e:
        # 预填失败不影响后续兜底流程
        logger.warning(f"OpenReview prefill skipped due to error: {e}")

    last_request_time = {
        "crossref": 0.0,
        "semanticscholar": 0.0,
        "arxiv": 0.0,
        "openalex": 0.0,
    }
    success = 0
    failed = 0
    skipped = 0

    for i, paper in enumerate(papers, 1):
        doi = (paper.get("doi") or "").strip()
        title = (paper.get("title") or "").strip()

        # 跳过已有非空 abstract 的
        if paper.get("abstract") and str(paper.get("abstract")).strip():
            skipped += 1
            continue

        logger.info(f"[{i}/{len(papers)}] Fetching abstract: {title[:60]}... (DOI: {doi or 'N/A'})")
        abstract = None

        if doi:
            # 优先 Crossref
            abstract, api_title, last_request_time["crossref"] = _fetch_crossref_abstract(
                doi, last_request_time["crossref"], min_interval=sleep_sec, max_retries=max_retries,
                contact_email=contact_email
            )
            if abstract and api_title and not is_title_match(api_title, title):
                logger.warning(
                    f"  -> Crossref title mismatch for DOI {doi}: "
                    f"expected '{title[:80]}...', got '{api_title[:80]}...'"
                )
                abstract = None
            # Crossref 失败则尝试 Semantic Scholar
            if not abstract:
                abstract, api_title, last_request_time["semanticscholar"] = _fetch_semantic_scholar_abstract(
                    doi, last_request_time["semanticscholar"], min_interval=sleep_sec, max_retries=max_retries
                )
                if abstract and api_title and not is_title_match(api_title, title):
                    logger.warning(
                        f"  -> Semantic Scholar title mismatch for DOI {doi}: "
                        f"expected '{title[:80]}...', got '{api_title[:80]}...'"
                    )
                    abstract = None

        # Crossref + SS 都失败，尝试 arXiv 作为补充
        if not abstract and title:
            abstract, api_title, last_request_time["arxiv"] = _fetch_arxiv_abstract(
                title, last_request_time["arxiv"], min_interval=max(sleep_sec, 3.0), max_retries=max_retries
            )
            if abstract and api_title and not is_title_match(api_title, title):
                logger.warning(
                    f"  -> arXiv title mismatch: "
                    f"expected '{title[:80]}...', got '{api_title[:80]}...'"
                )
                abstract = None

        # arXiv 也失败，尝试 OpenAlex 作为最终兜底（基于 DOI）
        if not abstract and doi:
            abstract, api_title, last_request_time["openalex"] = _fetch_openalex_abstract(
                doi, last_request_time["openalex"], min_interval=sleep_sec, max_retries=max_retries,
                contact_email=contact_email
            )
            if abstract and api_title and not is_title_match(api_title, title):
                logger.warning(
                    f"  -> OpenAlex title mismatch for DOI {doi}: "
                    f"expected '{title[:80]}...', got '{api_title[:80]}...'"
                )
                abstract = None

        if abstract and len(abstract.strip()) >= 5:
            paper["abstract"] = abstract
            related_code = extract_github_links(abstract)
            paper["related_code"] = related_code
            if related_code:
                logger.info(f"  -> Related code: {related_code}")
            success += 1
            logger.info(f"  -> OK ({len(abstract)} chars)")
        else:
            paper["abstract"] = ""
            failed += 1
            if abstract:
                logger.info(f"  -> Rejected (too short, {len(abstract.strip())} chars)")
            else:
                logger.info("  -> Failed")

    logger.info(f"Abstract fetch done. Success: {success}, Failed: {failed}, Skipped: {skipped}")
    return papers


def _translate_with_qwen_mt(text: str, client, max_retries: int = 3):
    """调用阿里云百炼 Qwen-MT-plus 将文本翻译为中文，失败返回 None。

    使用 OpenAI 兼容接口（openai SDK）调用，逐条翻译。
    """
    if not text or client is None:
        return None

    for attempt in range(1, max_retries + 1):
        try:
            completion = client.chat.completions.create(
                model="qwen-mt-plus",
                messages=[{"role": "user", "content": text}],
                extra_body={
                    "translation_options": {
                        "source_lang": "auto",
                        "target_lang": "Chinese",
                    }
                },
            )
            content = completion.choices[0].message.content
            if content and content.strip():
                return content.strip()
            return None
        except Exception as e:
            err_str = str(e)
            # 对限流错误做更长的等待
            if "rate limit" in err_str.lower() or "429" in err_str:
                wait = 2 ** attempt
                logger.warning(f"Rate limited (Qwen-MT), waiting {wait}s...")
                time.sleep(wait)
                continue
            logger.warning(f"Qwen-MT attempt {attempt} failed: {e}")
            if attempt < max_retries:
                time.sleep(2 ** attempt)
    return None


def translate_abstracts_for_papers(papers, api_key="", sleep_sec=0.5, max_retries=3):
    """为成功获取英文摘要的论文批量翻译中文摘要（abstract_cn）。

    Args:
        papers: 论文 dict 列表，每个 dict 应包含 abstract 字段。
        api_key: 阿里云百炼 API Key。
        sleep_sec: 两次翻译请求之间的间隔（秒），默认 0.5。
        max_retries: 每个请求的最大重试次数。

    Returns:
        传入的 papers 列表（原地修改，为每个 dict 添加/更新 abstract_cn 字段）。
    """
    if not api_key:
        logger.warning("DASHSCOPE_API_KEY not set, skipping translation.")
        return papers
    try:
        from openai import OpenAI
    except ImportError:
        logger.error("openai package is not installed. Run: pip install openai")
        return papers
    client = OpenAI(
        api_key=api_key,
        base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
    )

    targets = []
    for paper in papers:
        abstract = str(paper.get("abstract") or "").strip()
        existing_cn = str(paper.get("abstract_cn") or "").strip()
        if abstract and not existing_cn:
            targets.append(paper)

    if not targets:
        logger.info("No papers need Chinese translation.")
        return papers

    logger.info(f"Starting Chinese translation for {len(targets)} papers...")
    success = 0
    failed = 0

    for i, paper in enumerate(targets, 1):
        abstract = paper["abstract"]
        title = (paper.get("title") or "").strip()
        logger.info(f"[{i}/{len(targets)}] Translating: {title[:60]}...")
        translated = _translate_with_qwen_mt(abstract, client, max_retries=max_retries)
        if translated:
            paper["abstract_cn"] = translated
            success += 1
            logger.info(f"  -> OK ({len(translated)} chars)")
        else:
            paper["abstract_cn"] = ""
            failed += 1
            logger.info("  -> Failed")
        if i < len(targets):
            time.sleep(sleep_sec)

    logger.info(f"Translation done. Success: {success}, Failed: {failed}")
    return papers


def _fetch_crossref_doi(title: str, last_request_time: float, min_interval: float = 1.0, max_retries: int = 3, contact_email: str = ""):
    """通过 Crossref 搜索 API 用标题查找 DOI，返回 (doi_or_None, api_title_or_None, last_request_time)。"""
    encoded_title = urllib.parse.quote(title)
    url = f"https://api.crossref.org/works?query.title={encoded_title}&rows=1"
    agent = f"FL-paper-update-tracker/1.0 (mailto:{contact_email})" if contact_email else "FL-paper-update-tracker/1.0"
    headers = {"User-Agent": agent}
    for attempt in range(1, max_retries + 1):
        try:
            resp, last_request_time = _rate_limited_request(
                url, last_request_time, min_interval=min_interval, timeout=10, headers=headers
            )
            if resp.status_code in (404, 403):
                return None, None, last_request_time
            if resp.status_code == 429:
                _sleep_for_retry("Rate limited (Crossref search)", attempt, response=resp)
                continue
            resp.raise_for_status()
            data = resp.json()
            items = data.get("message", {}).get("items", [])
            if not items:
                return None, None, last_request_time
            item = items[0]
            doi = item.get("DOI", "").strip()
            raw_title = item.get("title")
            if isinstance(raw_title, list) and raw_title:
                api_title = str(raw_title[0]).strip() or None
            elif raw_title:
                api_title = str(raw_title).strip() or None
            else:
                api_title = None
            if doi:
                return doi, api_title, last_request_time
            return None, api_title, last_request_time
        except requests.exceptions.Timeout:
            logger.warning(f"Crossref search timeout for '{title[:60]}...', attempt {attempt}")
            if attempt < max_retries:
                _sleep_for_retry("Crossref search timeout", attempt)
        except Exception as e:
            logger.warning(f"Crossref search attempt {attempt} failed for '{title[:60]}...': {e}")
            if attempt < max_retries:
                _sleep_for_retry("Crossref search failure", attempt)
    return None, None, last_request_time


def _fetch_semantic_scholar_doi(title: str, last_request_time: float, min_interval: float = 1.0, max_retries: int = 3):
    """通过 Semantic Scholar 搜索 API 用标题查找 DOI，返回 (doi_or_None, api_title_or_None, last_request_time)。"""
    encoded_title = urllib.parse.quote(title)
    url = f"https://api.semanticscholar.org/graph/v1/paper/search?query={encoded_title}&fields=title,externalIds&limit=1"
    for attempt in range(1, max_retries + 1):
        try:
            resp, last_request_time = _rate_limited_request(
                url, last_request_time, min_interval=min_interval, timeout=10
            )
            if resp.status_code in (404, 403):
                return None, None, last_request_time
            if resp.status_code == 429:
                _sleep_for_retry("Rate limited (SS search)", attempt, response=resp)
                continue
            resp.raise_for_status()
            data = resp.json()
            papers = data.get("data", [])
            if not papers:
                return None, None, last_request_time
            paper = papers[0]
            api_title = paper.get("title")
            if api_title:
                api_title = str(api_title).strip() or None
            external_ids = paper.get("externalIds", {})
            doi = (external_ids.get("DOI") or "").strip()
            if doi:
                return doi, api_title, last_request_time
            return None, api_title, last_request_time
        except requests.exceptions.Timeout:
            logger.warning(f"SS search timeout for '{title[:60]}...', attempt {attempt}")
            if attempt < max_retries:
                _sleep_for_retry("SS search timeout", attempt)
        except Exception as e:
            logger.warning(f"SS search attempt {attempt} failed for '{title[:60]}...': {e}")
            if attempt < max_retries:
                _sleep_for_retry("SS search failure", attempt)
    return None, None, last_request_time


def _fetch_dblp_doi(key: str, last_request_time: float, min_interval: float = 1.0, max_retries: int = 3, contact_email: str = ""):
    """通过 DBLP XML API 用论文 key 重新查询 DOI，返回 (doi_or_None, api_title_or_None, last_request_time)。

    DBLP 的搜索 API 有时无法按 key 精确命中，因此直接请求单条记录的 XML 端点
    (https://dblp.org/rec/{key}.xml)。解析 <doi> 标签，若不存在则从 <ee>
    中以 https://doi.org/ 前缀提取 DOI。
    """
    if not key:
        return None, None, last_request_time
    import xml.etree.ElementTree as ET

    url = f"https://dblp.org/rec/{key}.xml"
    for attempt in range(1, max_retries + 1):
        try:
            now = time.time()
            wait = max(0.0, min_interval - (now - last_request_time))
            if wait > 0:
                time.sleep(wait + random.uniform(0.0, 0.2))
            resp, _ = _dblp_get(url, timeout=10, contact_email=contact_email)
            last_request_time = time.time()
            if resp.status_code in (404, 403):
                return None, None, last_request_time
            if resp.status_code == 429:
                _sleep_for_retry("Rate limited (DBLP)", attempt, response=resp)
                continue
            resp.raise_for_status()
            if _is_anubis_challenge(resp):
                # Anubis 挑战求解失败（难度过高等），重试无意义，快速失败
                logger.warning(f"DBLP returned unsolved Anubis challenge page for key '{key}', giving up")
                return None, None, last_request_time
            root = ET.fromstring(resp.content)
            # DBLP XML root is <dblp>, first child is the record element
            record = root.find(".")
            if record is None or len(root) == 0:
                return None, None, last_request_time
            record = root[0]

            api_title = None
            title_elem = record.find("title")
            if title_elem is not None and title_elem.text:
                api_title = title_elem.text.strip()

            # 1. 优先使用显式的 <doi> 标签
            doi = None
            doi_elem = record.find("doi")
            if doi_elem is not None and doi_elem.text:
                doi = doi_elem.text.strip()

            # 2. 若 <doi> 不存在，尝试从 <ee> 中提取 DOI
            if not doi:
                ee_elem = record.find("ee")
                if ee_elem is not None and ee_elem.text:
                    doi = _extract_doi_from_ee(ee_elem.text.strip())

            if doi:
                return doi, api_title, last_request_time
            return None, api_title, last_request_time
        except requests.exceptions.Timeout:
            logger.warning(f"DBLP timeout for key '{key}', attempt {attempt}")
            if attempt < max_retries:
                _sleep_for_retry("DBLP timeout", attempt)
        except Exception as e:
            logger.warning(f"DBLP attempt {attempt} failed for key '{key}': {e}")
            if attempt < max_retries:
                _sleep_for_retry("DBLP failure", attempt)
    return None, None, last_request_time


def _extract_doi_from_ee(ee: str) -> str:
    """从 ee 超链接中提取 DOI，若非 DOI 格式则返回空字符串。

    支持的 DOI 链接格式：
      - https://doi.org/10.xxxx/...
      - http://doi.org/10.xxxx/...
      - https://dx.doi.org/10.xxxx/...
      - http://dx.doi.org/10.xxxx/...
      - doi:10.xxxx/...
    """
    if not ee:
        return ""
    ee = ee.strip()
    # 匹配常见 DOI URL 前缀并提取后续部分
    doi_prefixes = [
        "https://doi.org/",
        "http://doi.org/",
        "https://dx.doi.org/",
        "http://dx.doi.org/",
        "doi:",
    ]
    for prefix in doi_prefixes:
        if ee.lower().startswith(prefix.lower()):
            doi = ee[len(prefix):].strip()
            doi_cleaned = doi.split("?", 1)[0].split("#", 1)[0]
            doi = doi_cleaned.rstrip(DOI_TRAILING_PUNCTUATION)
            if DOI_PATTERN.match(doi):
                return doi
    return ""


def fetch_doi_for_papers(papers, sleep_sec=2.0, max_retries=4, contact_email="", overwrite=False):
    """为论文列表批量获取 DOI（默认仅补充缺失 DOI 的条目）。

    查询优先级：
      0. ee 字段直接提取（若 ee 为 DOI 格式，零成本获取）
      1. DBLP API（通过论文 key 重新查询，最权威）
      2. Crossref 搜索 API（通过标题搜索）
      3. Semantic Scholar 搜索 API（通过标题搜索）

    Args:
        papers: 论文 dict 列表，每个 dict 应包含 title 字段。
        sleep_sec: 两次请求之间的最小间隔（秒），默认 2.0（从 1.0 提升以降低限速风险）。
        max_retries: 每个 API 的最大重试次数。
        contact_email: 用于 Crossref User-Agent 的联系邮箱（可选）。
        overwrite: 是否对已有 DOI 的条目也重新获取。默认 False。

    Returns:
        传入的 papers 列表（原地修改，为每个 dict 添加/更新 doi 字段）。
    """
    last_request_time = {
        "dblp": 0.0,
        "crossref": 0.0,
        "semanticscholar": 0.0,
    }
    success = 0
    failed = 0
    skipped = 0

    for i, paper in enumerate(papers, 1):
        title = (paper.get("title") or "").strip()
        key = (paper.get("key") or "").strip()
        existing_doi = (paper.get("doi") or "").strip()

        if existing_doi and not overwrite:
            skipped += 1
            continue

        if not title:
            logger.info(f"[{i}/{len(papers)}] Skipping empty title")
            failed += 1
            continue

        logger.info(f"[{i}/{len(papers)}] Fetching DOI: {title[:60]}...")
        doi = None

        # 0. 优先从 ee 字段直接提取 DOI（零成本）
        ee = (paper.get("ee") or "").strip()
        if ee:
            doi = _extract_doi_from_ee(ee)
            if doi:
                logger.info(f"  -> Extracted DOI from ee: {doi}")

        # 1. ee 中无 DOI，则优先查询 DBLP API（通过 key 重新查询，最权威）
        if not doi and key:
            doi, api_title, last_request_time["dblp"] = _fetch_dblp_doi(
                key, last_request_time["dblp"], min_interval=sleep_sec, max_retries=max_retries,
                contact_email=contact_email
            )
            if doi and api_title and not is_title_match(api_title, title):
                logger.warning(
                    f"  -> DBLP title mismatch for key '{key}': "
                    f"expected '{title[:80]}...', got '{api_title[:80]}...'"
                )
                doi = None

        # 2. DBLP 失败则尝试 Crossref
        if not doi:
            doi, api_title, last_request_time["crossref"] = _fetch_crossref_doi(
                title, last_request_time["crossref"], min_interval=sleep_sec, max_retries=max_retries,
                contact_email=contact_email
            )
            if doi and api_title and not is_title_match(api_title, title):
                logger.warning(
                    f"  -> Crossref title mismatch for '{title[:80]}...': "
                    f"got '{api_title[:80]}...'"
                )
                doi = None

        # 3. Crossref 失败则尝试 Semantic Scholar
        if not doi:
            doi, api_title, last_request_time["semanticscholar"] = _fetch_semantic_scholar_doi(
                title, last_request_time["semanticscholar"], min_interval=sleep_sec, max_retries=max_retries
            )
            if doi and api_title and not is_title_match(api_title, title):
                logger.warning(
                    f"  -> Semantic Scholar title mismatch for '{title[:80]}...': "
                    f"got '{api_title[:80]}...'"
                )
                doi = None

        if doi:
            paper["doi"] = doi
            success += 1
            logger.info(f"  -> OK (DOI: {doi})")
        else:
            failed += 1
            logger.info("  -> Failed")

    logger.info(f"DOI fetch done. Success: {success}, Failed: {failed}, Skipped: {skipped}")
    return papers
