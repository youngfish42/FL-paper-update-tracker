#!/usr/bin/env python3
"""从 PaperVault 回填缓存摘要、代码链接，并生成缺失的中文翻译。"""

import argparse
import datetime
import os
import shutil
import sys
from pathlib import Path

import yaml
from loguru import logger

sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

from papervault import enrich_papers_from_papervault, resolve_cache_path
from utils import clean_abstract, translate_abstracts_for_papers

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass


def load_yaml(path):
    if not path.exists():
        return {}
    with open(path, "r", encoding="utf-8") as handle:
        return yaml.safe_load(handle) or {}


def save_yaml(path, data):
    with open(path, "w", encoding="utf-8") as handle:
        yaml.safe_dump(data, handle, sort_keys=False, indent=2, allow_unicode=True)


def run(year=None, retry_failed=False, clean_only=False):
    year = year or str(datetime.datetime.now().year)
    project_root = Path(__file__).parent.parent.resolve()
    cache_path = project_root / "cached" / "dblp.yaml"
    backup_path = project_root / "cached" / "dblp.yaml.bak"
    cache = load_yaml(cache_path)
    if not cache:
        logger.error(f"Failed to load cache from {cache_path}")
        sys.exit(1)

    if clean_only:
        changed = 0
        total = 0
        for items in cache.values():
            if not isinstance(items, list):
                continue
            for item in items:
                raw = item.get("abstract")
                if not raw or not str(raw).strip():
                    continue
                total += 1
                cleaned = clean_abstract(raw)
                if cleaned != raw:
                    item["abstract"] = cleaned
                    changed += 1
        logger.info(f"Cleaned {changed}/{total} abstracts.")
        if changed:
            shutil.copy2(cache_path, backup_path)
            save_yaml(cache_path, cache)
        return

    targets = []
    for items in cache.values():
        if not isinstance(items, list):
            continue
        for item in items:
            if year != "all" and str(item.get("year", "")) != str(year):
                continue
            abstract = str(item.get("abstract") or "").strip()
            abstract_cn = str(item.get("abstract_cn") or "").strip()
            if not abstract or not abstract_cn:
                targets.append(item)
    logger.info(f"PaperVault backfill targets: {len(targets)} (year={year})")
    if not targets:
        return

    with open(project_root / "config.yaml", "r", encoding="utf-8") as handle:
        pv_cfg = (yaml.safe_load(handle) or {}).get("papervault", {})
    source_path = resolve_cache_path(pv_cfg, project_root)
    filled = enrich_papers_from_papervault(targets, source_path)
    logger.info(f"Filled {filled} abstracts from PaperVault")
    translate_abstracts_for_papers(
        targets,
        api_key=os.getenv("DASHSCOPE_API_KEY", ""),
        sleep_sec=0.5,
        max_retries=3,
    )
    shutil.copy2(cache_path, backup_path)
    save_yaml(cache_path, cache)
    logger.info(f"Cache saved: {cache_path}")


if __name__ == "__main__":
    default_year = str(datetime.datetime.now().year)
    parser = argparse.ArgumentParser(description="Backfill cached abstracts from PaperVault")
    parser.add_argument("--year", type=str, default=default_year, help="Year to process, or 'all'")
    parser.add_argument("--retry-failed", action="store_true", help="Retry entries whose abstracts are still empty")
    parser.add_argument("--clean-only", action="store_true", help="Only clean existing abstract whitespace")
    args = parser.parse_args()
    run(year=args.year, retry_failed=args.retry_failed, clean_only=args.clean_only)
