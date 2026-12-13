from fire import Fire
from loguru import logger
import datetime
import os
from pathlib import Path

import yaml

from papervault import (
    add_identities,
    build_identity_index,
    convert_record,
    KeywordMatcher,
    is_known_paper,
    iter_records,
    resolve_cache_path,
)
from utils import (
    init,
    get_topic_short_name,
    format_title_topics,
    translate_abstracts_for_papers,
    build_issue_message,
)

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass


class Scaffold:
    def run(
        self,
        env: str = "dev",
        cfg: str = "./../config.yaml",
        primary_only: bool = False,
        all_years: bool = False,
        dry_run: bool = False,
    ):
        init(cfg_path=cfg)
        project_root = Path(__file__).resolve().parent.parent
        with open(cfg, "r", encoding="utf-8") as handle:
            raw_cfg = yaml.safe_load(handle) or {}
        pv_cfg = raw_cfg.get("papervault", {})
        venues = pv_cfg.get("venues", [])
        title_keywords = pv_cfg.get("title_keywords", [])
        abstract_keywords = pv_cfg.get("abstract_keywords", [])
        if not venues or not isinstance(venues, list):
            raise ValueError("papervault.venues must contain at least one venue")
        if not title_keywords and not abstract_keywords:
            raise ValueError("Configure at least one PaperVault title or abstract keyword")
        if primary_only:
            logger.info("primary_only is deprecated for PaperVault; all local rules are evaluated in one pass")

        logger.info(
            f"running with env: {env}, all_years: {all_years}, dry_run: {dry_run}, "
            f"venues: {len(venues)}, title rules: {len(title_keywords)}, abstract rules: {len(abstract_keywords)}"
        )
        source_path = resolve_cache_path(pv_cfg, project_root)
        matcher = KeywordMatcher(title_keywords, abstract_keywords)
        cache_path = project_root / "cached" / "dblp.yaml"
        if cache_path.exists():
            with open(cache_path, "r", encoding="utf-8") as handle:
                cache = yaml.safe_load(handle) or {}
        else:
            cache = {}
        cached_papers = [
            paper for papers in cache.values() if isinstance(papers, list) for paper in papers
        ]
        identities = build_identity_index(cached_papers)

        current_year = datetime.datetime.now().year
        min_year = None if all_years else current_year - 3
        max_year = None if all_years else current_year + 1
        new_items_by_venue = {venue: [] for venue in venues}
        stats = {
            "candidates": 0,
            "title_hits": 0,
            "abstract_hits": 0,
            "duplicates": 0,
        }

        for venue, year, record in iter_records(source_path, venues, min_year, max_year):
            stats["candidates"] += 1
            title = str(record.get("paper_name") or "").strip()
            abstract = str(record.get("paper_abstract") or "").strip()
            matches = matcher.match(title, abstract)
            if not matches:
                continue
            fields = {field for field, _ in matches}
            if "title" in fields:
                stats["title_hits"] += 1
            if "abstract" in fields:
                stats["abstract_hits"] += 1
            paper = convert_record(venue, year, record)
            if not paper["title"]:
                continue
            if is_known_paper(identities, paper):
                stats["duplicates"] += 1
                continue
            paper["matched_fields"] = sorted(fields)
            paper["matched_keywords"] = [f"{field}:{group}" for field, group in matches]
            new_items_by_venue[venue].append(paper)
            add_identities(identities, paper)

        new_items_by_venue = {
            venue: items for venue, items in new_items_by_venue.items() if items
        }
        new_items = [paper for items in new_items_by_venue.values() for paper in items]
        topic_new_items = {f"papervault:{venue}": items for venue, items in new_items_by_venue.items()}
        topic_order = list(topic_new_items)
        topic_first_topic = {name: name for name in topic_new_items}

        for venue, items in new_items_by_venue.items():
            title_only = sum(item["matched_fields"] == ["title"] for item in items)
            abstract_only = sum(item["matched_fields"] == ["abstract"] for item in items)
            logger.info(
                f"{venue}: +{len(items)} (title-only={title_only}, abstract-only={abstract_only}, both={len(items) - title_only - abstract_only})"
            )
            if dry_run:
                for item in items:
                    logger.debug(f"  {item['year']} {item['title']} [{', '.join(item['matched_keywords'])}]")
        logger.info(
            f"PaperVault scan done: candidates={stats['candidates']}, title_hits={stats['title_hits']}, "
            f"abstract_hits={stats['abstract_hits']}, duplicates={stats['duplicates']}, new={len(new_items)}"
        )

        if new_items and not all_years and not dry_run:
            translate_abstracts_for_papers(
                new_items,
                api_key=os.getenv("DASHSCOPE_API_KEY", ""),
                sleep_sec=0.5,
                max_retries=3,
            )

        if new_items and not dry_run:
            for venue, items in new_items_by_venue.items():
                cache.setdefault(f"papervault:{venue}", []).extend(items)
            with open(cache_path, "w", encoding="utf-8") as handle:
                yaml.safe_dump(cache, handle, sort_keys=False, indent=2, allow_unicode=True)
            logger.info(f"Cache saved: {cache_path}")

        msg = build_issue_message(topic_order, topic_new_items, topic_first_topic)
        logger.info(f"Issue message generated: {len(msg)} chars\n{msg}")
        if env == "prod" and new_items and not dry_run:
            env_file = os.getenv("GITHUB_ENV")
            if not env_file:
                raise ValueError("GITHUB_ENV is not set")
            title_topics = format_title_topics([
                get_topic_short_name(topic) for topic in topic_order
            ])
            delimiter = "FL_PAPER_UPDATE_MSG_EOF"
            with open(env_file, "a", encoding="utf-8") as handle:
                handle.write(f"MSG<<{delimiter}\n{msg}\n{delimiter}\n")
                handle.write(f"ISSUE_TITLE_TOPICS={title_topics}\n")


if __name__ == "__main__":
    Fire(Scaffold)
