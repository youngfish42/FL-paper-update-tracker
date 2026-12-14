# Agent Guidance for FL-paper-update-tracker

> Keep this file synchronized with architecture, matching, cache and workflow changes.

## Project Overview

FL-paper-update-tracker tracks Federated Learning papers from the Hugging Face dataset [`youngfish42/PaperVault`](https://huggingface.co/datasets/youngfish42/PaperVault). It is a satellite project of [Awesome-FL](https://github.com/youngfish42/Awesome-FL).

### Workflow

1. GitHub Actions runs daily, on pushes to `main`, and manually.
2. `src/main.py` loads `config.yaml`, synchronizes `cache/cache.jsonl.gz` with `huggingface_hub`, and streams it once.
3. Records are filtered by configured PaperVault venue, year, title rules and abstract rules.
4. Normalized title, URL and DOI identities from `cached/dblp.yaml` prevent duplicate reports and locate cached records for field-level metadata updates.
5. Empty cached `abstract`, `related_code` and `doi` fields are filled independently, even when the record no longer matches current keywords. New and cached papers with missing translations enter the Qwen-MT-plus queue; only new papers trigger Issues.
6. `scripts/convert_cache_to_md.py` regenerates `FL-Papers.md`.
7. The workflow commits cache/archive changes and creates a per-venue summary Issue when new papers exist.

## Tech Stack

- Python 3.10+
- `fire`, `requests`, `loguru`, `ezkfg`, `pyyaml`, `python-dotenv`
- `huggingface_hub` for read-only dataset synchronization
- `openai` for the Qwen-MT-plus OpenAI-compatible translation API
- GitHub Actions

## Structure

- `src/papervault.py`: source resolution, streaming JSONL.gz parser, venue/year parsing, metadata conversion, compiled title/abstract matcher, identity deduplication and field-level metadata backfill.
- `src/main.py`: one-pass orchestration, translation, cache writes and `GITHUB_ENV` output.
- `src/utils.py`: Issue formatting, archive anchors, translation, GitHub-link extraction and optional DOI backfill helpers. Legacy network helpers used only by maintenance scripts may remain.
- `cached/dblp.yaml`: persistent reported-paper cache. The filename is historical and intentionally retained for compatibility.
- `cached/papervault/`: git-ignored Hugging Face download.
- `scripts/fetch_abstracts.py`: fills empty cached abstracts/code links/DOIs from PaperVault, then translates; pure translation does not download the source.
- `scripts/fetch_related_code.py`: extracts missing code links from cached abstracts.
- `scripts/fetch_dois.py`: optional DOI maintenance using publication URLs and external metadata APIs.
- `scripts/convert_cache_to_md.py`: categorized `FL-Papers.md` renderer.
- `config.yaml`: PaperVault source, venue and matching rules.

## PaperVault Source

Default artifact:

```text
dataset: youngfish42/PaperVault
filename: cache/cache.jsonl.gz
```

Each record contains `conf`, `paper_name`, `paper_authors`, `paper_url`, `paper_abstract`, `paper_code`. `conf` such as `NIPS2025` supplies series and year. `#` means empty. `paper_code` takes precedence over links found in the abstract.

The reader is streaming; do not replace it with a whole-corpus list. `KeywordMatcher` precompiles all configured abstract phrases into one combined regular expression and reuses compiled title tokens. Preserve this design: normalizing every abstract once per keyword group is prohibitively slow.

Source controls:

- `PAPERVAULT_CACHE_PATH`: explicit local JSONL.gz; skips downloading.
- `PAPERVAULT_OFFLINE=1`: use the existing tracker download without refreshing.
- `HF_TOKEN`: Optional Hugging Face credential passed directly to `hf_hub_download`. Public reads work without it; authenticated reads can use higher Hub limits when available. `watch.yml`, `fetch-all-years.yml` and `backfill-abstracts.yml` inject `secrets.HF_TOKEN`.
- `papervault.local_path` / `papervault.offline`: config equivalents.

A failed refresh can use an existing downloaded copy with a warning. Missing local data is fatal.

## Configuration and Matching

```yaml
papervault:
  dataset: youngfish42/PaperVault
  filename: cache/cache.jsonl.gz
  venues: [IJCAI, AAAI, NIPS, ICML, MLJ]
  title_keywords: [federate, grad inversion, FedAvg]
  abstract_keywords: [federated learning, gradient inversion]
  mails: ["im.young@foxmail.com"]
```

Venue names are PaperVault series codes without years. Important aliases include `NIPS → NeurIPS`, `MLJ → Machine Learning`, `SP → S&P`, `USS → USENIX Security`, `EUROSYS → EuroSys`, `MLSYS → MLSys`. Update both Issue and archive maps when adding aliases.

All text is Unicode-normalized, case-folded and punctuation/hyphen normalized.

### Title rules

- `|` separates OR alternatives.
- Spaces inside an alternative are AND.
- Every query token must prefix-match a title token.
- Token order and adjacency are not required.

Examples: `federate` matches `federated`; `grad inversion` matches `gradient inversion` and titles where the words occur in another order.

### Abstract rules

- `|` separates OR alternatives.
- Tokens must occur in order as a contiguous phrase with token boundaries.
- The last token permits prefix expansion (`image match` → `image matching`).
- Abstract-only rules should be domain-specific. Broad phrases can admit papers that merely mention a technique in passing.

Title and abstract matches are ORed. `matched_fields` and `matched_keywords` preserve the evidence. FL's abstract configuration deliberately excludes the broad collaborative-learning phrases while retaining them for titles.

## Year Filtering

Default: `[current_year - 3, current_year + 1]`.

`--all_years` disables this window and skips batch translation, but stores PaperVault abstracts. Update implementation and documentation together if the window changes.

## Cache and Deduplication

Old DBLP topic keys remain valid and are the reported-paper baseline. New keys are:

```text
papervault:ICML
papervault:NIPS
```

Before scanning, index all cached papers by:

- `normalize_title`: Unicode/case/hyphen/whitespace/trailing-period insensitive with controlled LaTeX superscript/subscript expansion, while preserving semantic punctuation and word boundaries;
- `normalize_url`: stable URL normalization with DOI canonicalization, OpenReview forum/pdf ID unification and HTTP/HTTPS equivalence;
- lowercase DOI.

Update the same sets as new papers are accepted. This prevents duplicates across keyword groups, venues and DBLP/PaperVault source formats. Do not reduce this to exact title comparison: DBLP titles often have trailing periods and different URL forms. Preserve semantic punctuation and word boundaries: values such as `C++` / `C#` and `A B` / `AB` must not collapse to the same identity.

A separate cached-paper lookup retains record references. Stable URL/DOI matches take precedence and may cross publication-year boundaries. Title-only fallback requires a compatible year and exactly one candidate; ambiguous matches are skipped with a warning. Cached records are enriched independently of current keyword matches, and empty `abstract`, `related_code` and `doi` fields are updated without overwriting non-empty values. Metadata-only changes save the cache without creating an Issue.

Paper dicts retain existing fields (`author`, `title`, `venue`, `year`, `type`, `access`, `key`, `doi`, `ee`, `url`, `abstract`, `abstract_cn`, `related_code`) and add `source`, `source_conf`, `matched_fields`, `matched_keywords`. Missing new fields on old records are valid.

`primary_only` is a compatibility no-op. All rules run in the single local scan; the old DBLP two-phase query optimization no longer applies.

## Translation and Related Code

- Main paper collection does not call OpenReview, Crossref, Semantic Scholar, arXiv or OpenAlex for abstracts.
- `translate_abstracts_for_papers()` fills missing `abstract_cn` from non-empty English abstracts using Qwen-MT-plus. New and cached papers inside the year window are queued, so later runs retry missing or failed translations.
- Missing `DASHSCOPE_API_KEY` skips translation without blocking collection and leaves entries eligible for the next run.
- `related_code` comes from `paper_code` first and abstract GitHub extraction second. Empty code and DOI fields can be enriched even when the source abstract is empty.
- Standalone backfill uses the same stable-ID precedence and unique, year-compatible title fallback as the main runner. Abstract, code-link and DOI fields are filled independently without overwriting existing values. It resolves PaperVault only for metadata targets and writes only when fields change.

## Issues and Archive

Automatic FL Issues contain only venue archive links and `[+N]` counts, not individual titles. `get_topic_short_name`, `get_archive_venue_name` and `get_msg` support both legacy DBLP and `papervault:` keys.

`build_issue_message` retains the 60,000-character `MSG` budget. `src/main.py` writes standard multiline `GITHUB_ENV` values for `MSG` and `ISSUE_TITLE_TOPICS`.

`convert_cache_to_md.py` reads every cache topic, maps PaperVault aliases, sorts by category/year/venue, and emits PUB/CODE links. Unknown venues are skipped with warnings.

## Workflows

`watch.yml` is one workflow whose identity is its file path; the top-level `name` is only a display label. The DBLP-to-PaperVault migration replaced that file in place, preserving its run history and triggers. Do not add a second scheduled PaperVault watcher: parallel files would duplicate scans, cache writes and Issues.

All workflows that mutate paper data share `${{ github.repository }}-paper-data-write` with `cancel-in-progress: false`, so scheduled, push, all-years, abstract and DOI jobs serialize instead of racing the cache. They use repository-local Git configuration and `git pull --rebase` plus a normal push; force pushes are not allowed.

- `watch.yml`: Scheduled/push/manual PaperVault collection, archive generation, commit and Issue. Requires `contents: write` and `issues: write`. A missing `DASHSCOPE_API_KEY` produces an explicit warning and only skips translation.
- `fetch-all-years.yml`: Manual all-years collection with optional Issue creation, using the same write permissions.
- `backfill-abstracts.yml`: Manual PaperVault backfill and Chinese translation with `contents: write`.
- `backfill-dois.yml`: Optional DOI maintenance with `contents: write`.

Watch and all-years jobs create or update the Issue before pushing data, using `update_existing: true` and `search_existing: open`. Issue failure stops the push so the next run retries notification. Push failure can be rerun without creating a duplicate open Issue. Archive links point to the new content after the subsequent push completes.

If environment variables or Issue formatting change, update the workflow and template together.

## Local Verification

Use the provided conda environment when working on this machine:

```bash
source F:/Miniforge3/etc/profile.d/conda.sh && conda activate llm
cd src
python main.py run --env=dev --dry_run
```

`--dry_run` performs the real source scan and message build without cache writes, translation calls or `GITHUB_ENV` writes. Use `PAPERVAULT_CACHE_PATH=D:/git/youngfish/PaperVault/cache/cache.jsonl.gz` for a fast local-data check.

Normal dev runs write `cached/dblp.yaml` but do not write `GITHUB_ENV`.

The project has no persistent test suite. Use inline matcher/identity assertions, temporary miniature JSONL caches for end-to-end checks, `python -m compileall src scripts`, YAML parsing and real dry-runs. Inspect pure-abstract matches when changing rules.

## Maintenance Notes

### Add a venue

1. Confirm the series exists in PaperVault and identify its code.
2. Add it to `papervault.venues`.
3. Add display aliases to `src/utils.py` and `scripts/convert_cache_to_md.py` when needed.
4. Update README supported venues and relevant documentation.
5. Dry-run and inspect counts.

### Add or tune keywords

1. Decide whether the phrase is sufficiently specific for abstracts; broad stems may be title-only.
2. Add a title or abstract group in `config.yaml`.
3. Add matching assertions for prefix, AND/OR, phrase adjacency and boundaries as applicable.
4. Run a real dry-run and inspect pure-abstract results for noise.

### Reset cache

Removing `cached/dblp.yaml` makes every matching record new and can trigger substantial translation and notification volume. Prefer targeted maintenance and always dry-run first.
