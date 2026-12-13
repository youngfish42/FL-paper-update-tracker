from fire import Fire
from loguru import logger
import datetime
import os
from pathlib import Path

import yaml

from papervault import (
    add_identities,
    build_cached_paper_index,
    build_identity_index,
    clean_value,
    convert_record,
    enrich_cached_paper,
    find_cached_papers,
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
        cached_index = build_cached_paper_index(cached_papers)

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

        enriched_cached_ids = set()
        for venue, year, record in iter_records(source_path, venues, min_year, max_year):
            stats["candidates"] += 1
            title = str(record.get("paper_name") or "").strip()
            abstract = str(record.get("paper_abstract") or "").strip()
            matches = matcher.match(title, abstract)
            paper = None
            cached_matches = []
            if matches:
                fields = {field for field, _ in matches}
                if "title" in fields:
                    stats["title_hits"] += 1
                if "abstract" in fields:
                    stats["abstract_hits"] += 1
                paper = convert_record(venue, year, record)
                cached_matches = find_cached_papers(cached_index, paper)
            else:
                identity = {"title": title, "ee": record.get("paper_url"), "doi": ""}
                cached_matches = find_cached_papers(cached_index, identity)
                if cached_matches:
                    paper = convert_record(venue, year, record)

            if cached_matches:
                stats["duplicates"] += 1
                for cached in cached_matches:
                    changed = enrich_cached_paper(cached, paper)
                    if changed:
                        enriched_cached_ids.add(id(cached))
                        logger.debug(f"Enriched cached paper {cached.get('title', '')}: {', '.join(changed)}")
                continue
            if not matches or not paper["title"]:
                continue
            if is_known_paper(identities, paper):
                stats["duplicates"] += 1
                continue
            fields = {field for field, _ in matches}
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
            f"abstract_hits={stats['abstract_hits']}, duplicates={stats['duplicates']}, "
            f"enriched_cached={len(enriched_cached_ids)}, new={len(new_items)}"
        )

        translation_targets = []
        if not all_years:
            translation_targets.extend(
                paper for paper in new_items
                if clean_value(paper.get("abstract")) and not clean_value(paper.get("abstract_cn"))
            )
            for paper in cached_papers:
                try:
                    year = int(paper.get("year", ""))
                except (TypeError, ValueError):
                    continue
                if not (min_year <= year <= max_year):
                    continue
                if clean_value(paper.get("abstract")) and not clean_value(paper.get("abstract_cn")):
                    translation_targets.append(paper)

        translated_count = 0
        logger.info(f"Translation queue: {len(translation_targets)} papers")
        if translation_targets and not dry_run:
            previous = {id(paper): clean_value(paper.get("abstract_cn")) for paper in translation_targets}
            translate_abstracts_for_papers(
                translation_targets,
                api_key=os.getenv("DASHSCOPE_API_KEY", ""),
                sleep_sec=0.5,
                max_retries=3,
            )
            translated_count = sum(
                bool(clean_value(paper.get("abstract_cn")))
                and clean_value(paper.get("abstract_cn")) != previous[id(paper)]
                for paper in translation_targets
            )

        if (new_items or enriched_cached_ids or translated_count) and not dry_run:
            for venue, items in new_items_by_venue.items():
                cache.setdefault(f"papervault:{venue}", []).extend(items)
            with open(cache_path, "w", encoding="utf-8") as handle:
                yaml.safe_dump(cache, handle, sort_keys=False, indent=2, allow_unicode=True)
            logger.info(
                f"Cache saved: {cache_path} "
                f"(new={len(new_items)}, enriched={len(enriched_cached_ids)}, translated={translated_count})"
            )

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
