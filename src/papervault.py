import gzip
import json
import os
import re
import unicodedata
import urllib.parse
from pathlib import Path

from loguru import logger


DEFAULT_DATASET = "youngfish42/PaperVault"
DEFAULT_FILENAME = "cache/cache.jsonl.gz"
CONF_PATTERN = re.compile(r"^(.*?)(\d{4})$")
DOI_PATTERN = re.compile(r"^10\.\d{4,9}/\S+$", re.IGNORECASE)
GITHUB_PATTERN = re.compile(
    r"https?://github\.com/[A-Za-z0-9_.\-]+/[A-Za-z0-9_.\-]+(?:/[^\s\)\]\}>\"'`]*)?"
)


def clean_value(value):
    if value is None:
        return ""
    value = str(value).strip()
    return "" if value == "#" else value


def normalize_tokens(text):
    normalized = unicodedata.normalize("NFKC", str(text or "")).casefold()
    normalized = re.sub(r"[^\w]+", " ", normalized, flags=re.UNICODE)
    return normalized.replace("_", " ").split()


def normalize_title(title):
    normalized = unicodedata.normalize("NFKC", str(title or "")).casefold().strip()
    normalized = re.sub(r"[-\u2010-\u2015]+", " ", normalized)
    normalized = normalized.replace("$", "")
    normalized = re.sub(r"[\^_]\{([A-Za-z0-9]+)\}", r"\1", normalized)
    normalized = re.sub(r"\^([A-Za-z0-9]+)", r"\1", normalized)
    normalized = re.sub(r"_([0-9]+)", r"\1", normalized)
    normalized = re.sub(r"\s+", " ", normalized)
    return normalized.rstrip(".。").rstrip()


def extract_doi(url):
    value = clean_value(url)
    if not value:
        return ""
    if value.lower().startswith("doi:"):
        value = value[4:].strip()
    else:
        parsed = urllib.parse.urlsplit(value)
        if parsed.hostname and parsed.hostname.lower() not in (
            "doi.org", "dx.doi.org", "www.doi.org"
        ):
            return ""
        if not parsed.hostname:
            return ""
        value = urllib.parse.unquote(parsed.path.lstrip("/"))
    value = value.split("?", 1)[0].split("#", 1)[0].rstrip(".,;:)]}>\"'")
    return value if DOI_PATTERN.match(value) else ""


def normalize_url(url):
    value = clean_value(url)
    if not value:
        return ""
    doi = extract_doi(value)
    if doi:
        return f"doi:{doi.casefold()}"
    parsed = urllib.parse.urlsplit(value)
    if not parsed.scheme or not parsed.netloc:
        return value.rstrip("/").casefold()
    host = (parsed.hostname or "").casefold()
    if host in ("openreview.net", "www.openreview.net"):
        paper_id = next(
            (value.strip() for key, value in urllib.parse.parse_qsl(parsed.query, keep_blank_values=True) if key.casefold() == "id" and value.strip()),
            "",
        )
        if paper_id:
            return f"openreview:{paper_id}"
    port = parsed.port
    netloc = host
    if port and not ((parsed.scheme.lower() == "https" and port == 443) or (parsed.scheme.lower() == "http" and port == 80)):
        netloc = f"{host}:{port}"
    ignored_params = {"utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content", "ref", "source"}
    query = urllib.parse.urlencode([
        (key, val) for key, val in urllib.parse.parse_qsl(parsed.query, keep_blank_values=True)
        if key.casefold() not in ignored_params
    ])
    path = parsed.path.rstrip("/")
    scheme = "https" if parsed.scheme.casefold() in ("http", "https") else parsed.scheme.casefold()
    return urllib.parse.urlunsplit((scheme, netloc, path, query, "")).casefold()


def parse_conf(conf):
    match = CONF_PATTERN.match(clean_value(conf))
    if not match:
        return "", ""
    venue, year = match.groups()
    return venue.strip().upper(), year


def split_keyword_group(group):
    return [alternative.strip() for alternative in str(group).split("|") if alternative.strip()]


def _title_matches_tokens(text_tokens, group):
    if not text_tokens:
        return False
    for alternative in split_keyword_group(group):
        query_tokens = normalize_tokens(alternative)
        if query_tokens and all(
            any(token.startswith(query_token) for token in text_tokens)
            for query_token in query_tokens
        ):
            return True
    return False


def title_matches(text, group):
    return _title_matches_tokens(normalize_tokens(text), group)


def _abstract_matches_tokens(text_tokens, group):
    if not text_tokens:
        return False
    for alternative in split_keyword_group(group):
        query_tokens = normalize_tokens(alternative)
        if not query_tokens or len(query_tokens) > len(text_tokens):
            continue
        for start in range(len(text_tokens) - len(query_tokens) + 1):
            candidate = text_tokens[start:start + len(query_tokens)]
            if all(candidate[index] == token for index, token in enumerate(query_tokens[:-1])) and candidate[-1].startswith(query_tokens[-1]):
                return True
    return False


def abstract_matches(text, group):
    return _abstract_matches_tokens(normalize_tokens(text), group)


def find_keyword_matches(title, abstract, title_keywords, abstract_keywords):
    return KeywordMatcher(title_keywords, abstract_keywords).match(title, abstract)


class KeywordMatcher:
    def __init__(self, title_keywords, abstract_keywords):
        self.title_groups = [
            (group, [normalize_tokens(alternative) for alternative in split_keyword_group(group)])
            for group in title_keywords
        ]
        self.abstract_group_names = {}
        patterns = []
        for index, group in enumerate(abstract_keywords):
            alternatives = []
            for alternative in split_keyword_group(group):
                tokens = normalize_tokens(alternative)
                if not tokens:
                    continue
                phrase = [re.escape(token) for token in tokens[:-1]]
                phrase.append(re.escape(tokens[-1]) + r"\w*")
                alternatives.append(r"\b" + r" ".join(phrase) + r"\b")
            if not alternatives:
                continue
            name = f"abstract_{index}"
            self.abstract_group_names[name] = group
            patterns.append(f"(?P<{name}>" + "|".join(f"(?:{pattern})" for pattern in alternatives) + ")")
        self.abstract_pattern = re.compile("|".join(patterns)) if patterns else None

    def match(self, title, abstract):
        matches = []
        title_tokens = normalize_tokens(title)
        for group, alternatives in self.title_groups:
            if any(
                query_tokens and all(
                    any(token.startswith(query_token) for token in title_tokens)
                    for query_token in query_tokens
                )
                for query_tokens in alternatives
            ):
                matches.append(("title", group))
        if self.abstract_pattern is not None:
            normalized_abstract = " ".join(normalize_tokens(abstract))
            found = set()
            for match in self.abstract_pattern.finditer(normalized_abstract):
                group = self.abstract_group_names[match.lastgroup]
                if group not in found:
                    matches.append(("abstract", group))
                    found.add(group)
        return matches


def resolve_cache_path(config, project_root):
    project_root = Path(project_root).resolve()
    local_path = os.getenv("PAPERVAULT_CACHE_PATH", "") or clean_value(config.get("local_path"))
    offline = os.getenv("PAPERVAULT_OFFLINE", "").casefold() in ("1", "true", "yes") or bool(config.get("offline", False))
    download_dir = project_root / "cached" / "papervault"
    filename = clean_value(config.get("filename")) or DEFAULT_FILENAME
    downloaded_path = download_dir / filename

    if local_path:
        path = Path(local_path).expanduser()
        if not path.is_absolute():
            path = project_root / path
        path = path.resolve()
        if not path.is_file():
            raise FileNotFoundError(f"PaperVault local cache does not exist: {path}")
        logger.info(f"Using local PaperVault cache: {path}")
        return path

    if offline:
        if not downloaded_path.is_file():
            raise FileNotFoundError(
                f"Offline mode requires an existing cache at {downloaded_path} or papervault.local_path"
            )
        logger.info(f"Using offline PaperVault cache: {downloaded_path}")
        return downloaded_path

    dataset = clean_value(config.get("dataset")) or DEFAULT_DATASET
    try:
        from huggingface_hub import hf_hub_download
        path = hf_hub_download(
            repo_id=dataset,
            filename=filename,
            repo_type="dataset",
            token=os.getenv("HF_TOKEN") or None,
            local_dir=str(download_dir),
        )
        logger.info(f"PaperVault cache synchronized from {dataset}/{filename}: {path}")
        return Path(path)
    except Exception as exc:
        if downloaded_path.is_file():
            logger.warning(f"PaperVault refresh failed ({exc}); using cached file: {downloaded_path}")
            return downloaded_path
        raise RuntimeError(f"Unable to download PaperVault cache from {dataset}/{filename}: {exc}") from exc


def iter_records(cache_path, venues, min_year=None, max_year=None):
    venues = {venue.upper() for venue in venues}
    with gzip.open(cache_path, "rt", encoding="utf-8") as handle:
        for line_number, line in enumerate(handle, 1):
            if not line.strip():
                continue
            try:
                record = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ValueError(f"Malformed PaperVault JSON on line {line_number} of {cache_path}: {exc}") from exc
            venue, year = parse_conf(record.get("conf"))
            if venue not in venues or not year:
                continue
            if min_year is not None and int(year) < min_year:
                continue
            if max_year is not None and int(year) > max_year:
                continue
            yield venue, year, record


def convert_record(venue, year, record):
    abstract = clean_value(record.get("paper_abstract"))
    related_code = clean_value(record.get("paper_code"))
    if not related_code:
        match = GITHUB_PATTERN.search(abstract)
        related_code = match.group(0).rstrip(".,;:'\")]}>") if match else ""
    paper_url = clean_value(record.get("paper_url"))
    authors = record.get("paper_authors") or []
    if not isinstance(authors, list):
        authors = [authors]
    return {
        "author": ", ".join(clean_value(author) for author in authors if clean_value(author)),
        "title": clean_value(record.get("paper_name")),
        "venue": venue,
        "year": year,
        "type": "",
        "access": "",
        "key": "",
        "doi": extract_doi(paper_url),
        "ee": paper_url,
        "url": paper_url,
        "abstract": abstract,
        "abstract_cn": "",
        "related_code": related_code,
        "source": "papervault",
        "source_conf": clean_value(record.get("conf")),
    }


def build_identity_index(papers):
    identities = {"titles": set(), "urls": set(), "dois": set()}
    for paper in papers:
        add_identities(identities, paper)
    return identities


def build_cached_paper_index(papers):
    index = {}
    for paper in papers:
        title = normalize_title(paper.get("title"))
        url = normalize_url(paper.get("ee") or paper.get("url"))
        doi = clean_value(paper.get("doi")).casefold()
        for key in (("title", title), ("url", url), ("doi", doi)):
            if key[1]:
                index.setdefault(key, []).append(paper)
    return index


def find_cached_papers(index, paper):
    title = normalize_title(paper.get("title"))
    url = normalize_url(paper.get("ee") or paper.get("url"))
    doi = clean_value(paper.get("doi")).casefold()
    stable_matches = []
    seen = set()
    for key in (("url", url), ("doi", doi)):
        if not key[1]:
            continue
        for cached in index.get(key, []):
            if id(cached) not in seen:
                stable_matches.append(cached)
                seen.add(id(cached))
    if stable_matches:
        return stable_matches
    if not title:
        return []

    candidates = index.get(("title", title), [])
    year = clean_value(paper.get("year"))
    compatible = [
        cached for cached in candidates
        if not year or not clean_value(cached.get("year")) or clean_value(cached.get("year")) == year
    ]
    if len(compatible) == 1:
        return compatible
    if len(compatible) > 1:
        logger.warning(
            f"Skipping ambiguous title-only cached-paper match: {title!r} "
            f"year={year or 'unknown'}, candidates={len(compatible)}"
        )
    return []


def needs_papervault_enrichment(paper):
    return any(
        not clean_value(paper.get(field))
        for field in ("abstract", "related_code", "doi")
    )


def enrich_cached_paper(cached, source):
    changed = []
    for field in ("abstract", "related_code", "doi"):
        if not clean_value(cached.get(field)) and clean_value(source.get(field)):
            cached[field] = clean_value(source.get(field))
            changed.append(field)
    return changed


def add_identities(identities, paper):
    title = normalize_title(paper.get("title"))
    url = normalize_url(paper.get("ee") or paper.get("url"))
    doi = clean_value(paper.get("doi")).casefold()
    if title:
        identities["titles"].add(title)
    if url:
        identities["urls"].add(url)
    if doi:
        identities["dois"].add(doi)


def is_known_paper(identities, paper):
    title = normalize_title(paper.get("title"))
    url = normalize_url(paper.get("ee") or paper.get("url"))
    doi = clean_value(paper.get("doi")).casefold()
    return bool(
        (title and title in identities["titles"])
        or (url and url in identities["urls"])
        or (doi and doi in identities["dois"])
    )


def enrich_papers_from_papervault(papers, cache_path):
    targets = [paper for paper in papers if needs_papervault_enrichment(paper)]
    cached_index = build_cached_paper_index(targets)

    if not targets:
        return 0
    enriched_ids = set()
    with gzip.open(cache_path, "rt", encoding="utf-8") as handle:
        for line_number, line in enumerate(handle, 1):
            if not line.strip():
                continue
            try:
                record = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ValueError(f"Malformed PaperVault JSON on line {line_number} of {cache_path}: {exc}") from exc
            venue, year = parse_conf(record.get("conf"))
            source = convert_record(venue, year, record)
            for paper in find_cached_papers(cached_index, source):
                if enrich_cached_paper(paper, source):
                    enriched_ids.add(id(paper))
    return len(enriched_ids)
