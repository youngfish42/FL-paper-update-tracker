# Technical Details

## Installation and Local Runs

Python 3.10+ is required.

```bash
pip install -r requirements.txt
cd src
python main.py run --env=dev --dry_run
python main.py run --env=dev
```

`--dry_run` downloads or reads the real PaperVault dataset, applies all filters and deduplication, and previews the Issue. It does not write the cache, call Qwen translation, or write `GITHUB_ENV`.

Additional flags:

- `--all_years`: Disable the default year window and skip batch translation for the run. PaperVault abstracts are still stored.
- `--primary_only`: Accepted for command compatibility; all local rules are evaluated in one pass, so it does not change results.

## PaperVault Source

The source artifact is `cache/cache.jsonl.gz` in the public Hugging Face dataset `youngfish42/PaperVault`. The tracker uses `huggingface_hub` to synchronize it into `cached/papervault/`, which is git-ignored. No `HF_TOKEN` is required for public reads.

Each JSON line has this shape:

```json
{
  "conf": "ICML2025",
  "paper_name": "Paper title",
  "paper_authors": ["Author A", "Author B"],
  "paper_url": "https://...",
  "paper_abstract": "Abstract text or #",
  "paper_code": "https://github.com/user/repo or #"
}
```

The reader streams the gzip file instead of loading the full corpus into memory. `conf` supplies both the series and year. Empty and `#` values are normalized to empty strings. DOI URLs populate `doi`; `paper_code` is preferred for `related_code`.

Source controls:

- `PAPERVAULT_CACHE_PATH=/path/to/cache.jsonl.gz`: Read a specific local file without downloading.
- `PAPERVAULT_OFFLINE=1`: Reuse `cached/papervault/cache/cache.jsonl.gz` without refreshing. A local path can also be configured explicitly.
- `HF_TOKEN`: Optional Hugging Face credential passed directly to `hf_hub_download`. Public reads work without it; authenticated reads can use higher Hub limits when available. `watch.yml`, `fetch-all-years.yml` and `backfill-abstracts.yml` inject `secrets.HF_TOKEN`.
- `papervault.local_path`: Repository configuration equivalent of `PAPERVAULT_CACHE_PATH`; the environment variable takes precedence.
- `papervault.offline`: Repository configuration equivalent of `PAPERVAULT_OFFLINE`.

If refresh fails and a previously downloaded tracker copy exists, the run logs a warning and uses that copy. A missing local copy is a hard error.

## Configuration

```yaml
papervault:
  dataset: youngfish42/PaperVault
  filename: cache/cache.jsonl.gz
  local_path: ""
  offline: false
  venues: [IJCAI, AAAI, NIPS, ICML, MLJ]
  title_keywords:
    - federate
    - grad inversion
    - FedAvg
  abstract_keywords:
    - federated learning
    - gradient inversion
  mails: ["im.young@foxmail.com"]
```

- `venues`: PaperVault series codes without a year. Use dataset names such as `NIPS`, `MLJ`, `SP`, `USS`, `EUROSYS` and `MLSYS`.
- `title_keywords`: Keyword groups applied to titles.
- `abstract_keywords`: Keyword groups applied to abstracts.
- `mails`: Contact address retained for the optional standalone DOI backfill APIs.

### Matching rules

Text is Unicode-normalized, case-folded and tokenized after punctuation/hyphen normalization.

For each title group:

1. `|` separates OR alternatives.
2. Space-separated tokens in one alternative are ANDed.
3. Every query token must prefix-match at least one title token; order and adjacency are not required.

For each abstract group:

1. `|` separates OR alternatives.
2. Tokens must occur in order as one contiguous phrase.
3. All tokens except the last require exact token equality; the last allows prefix expansion for forms such as `match` / `matching`.

Title and abstract matches are ORed. A paper is converted and cached once even when several groups or both fields match. `matched_fields` and `matched_keywords` record why it was selected.

## Cache and Deduplication

`cached/dblp.yaml` is retained as the cache path for compatibility with existing installations and Issue links. Its old DBLP topic keys are the reported-paper baseline. New entries are grouped under `papervault:<VENUE>` keys.

Before scanning, the runner indexes every cached paper by:

- normalized title (Unicode/case/hyphen/whitespace/trailing-period insensitive, controlled LaTeX superscript/subscript expansion, and preserved semantic punctuation/word boundaries),
- normalized publication URL (DOI canonicalization, OpenReview forum/pdf ID unification and HTTP/HTTPS equivalence),
- lowercase DOI.

The same identity sets are updated while scanning, providing global deduplication across venues and rules. New papers use the existing paper-dict fields plus `source`, `source_conf` and match metadata. Old entries do not need migration.

Cached records are also looked up independently of current keyword matches. Stable URL/DOI matches take precedence and may cross publication-year boundaries. Title-only fallback requires a compatible year and exactly one candidate; ambiguous matches are skipped with a warning. Empty `abstract`, `related_code` and `doi` fields are filled from newer PaperVault records without overwriting existing values. Metadata-only updates save the cache but do not create an Issue.

The normal year window is `[current_year - 3, current_year + 1]`. New and cached records with non-empty abstracts and missing `abstract_cn` enter the Qwen-MT-plus translation queue. Missing keys and individual failures leave entries queued for a later run instead of permanently marking them as complete.

## Output and Issues

`scripts/convert_cache_to_md.py` reads the mixed legacy/PaperVault cache and regenerates `FL-Papers.md`. Venue aliases map PaperVault names such as `NIPS` and `MLJ` to the existing display headings.

Automatic Issues contain one archive-linked heading and new-paper count per venue. Individual paper titles are not included. `MSG` and `ISSUE_TITLE_TOPICS` use the existing multiline `GITHUB_ENV` convention, with a 60,000-character message budget.

## Workflows

`watch.yml` is one workflow whose identity is its file path; its top-level `name` is only a display label. Replacing that file preserved the existing run history and triggers. A second scheduled PaperVault file is intentionally not used because parallel watchers would duplicate scans, cache writes and Issues.

All paper-data workflows share `${{ github.repository }}-paper-data-write` with `cancel-in-progress: false`, so watch, all-years, abstract and DOI jobs serialize cache mutations. They use repository-local Git configuration and `git pull --rebase` followed by a normal push, never a force push.

- `.github/workflows/watch.yml`: Scheduled/push/manual PaperVault run, Markdown regeneration, cache commit and Issue creation. Permissions are `contents: write` and `issues: write`. Missing translation credentials emit a warning and only skip Chinese translation.
- `.github/workflows/fetch-all-years.yml`: Manual all-years collection with optional Issue creation and the same permissions.
- `.github/workflows/backfill-abstracts.yml`: Manual PaperVault abstract/code backfill and Chinese translation with `contents: write`.
- `.github/workflows/backfill-dois.yml`: Optional DOI maintenance with `contents: write`.

Watch and all-years jobs create or update the Issue before committing and pushing data. `update_existing: true` and `search_existing: open` make retries idempotent. Issue failure prevents the cache push so the next run retries notification; push failure can be rerun without creating a duplicate open Issue. The archive link resolves to the updated content after the push completes.

The daily workflow does not call external abstract APIs. `DASHSCOPE_API_KEY` is only needed for Chinese translation.

## Maintenance Commands

```bash
# Backfill empty abstracts/code links for the current year, then translate
python scripts/fetch_abstracts.py

# All years
python scripts/fetch_abstracts.py --year all

# Only normalize existing abstract whitespace
python scripts/fetch_abstracts.py --clean-only

# Extract missing code links from cached abstracts
python scripts/fetch_related_code.py --year all

# Optional DOI backfill
python scripts/fetch_dois.py --year all

# Regenerate the archive
python scripts/convert_cache_to_md.py
```

Abstract backfill uses the same stable-ID precedence and unique, year-compatible title fallback as the main runner. Abstract, code-link and DOI fields are filled independently without overwriting existing values. The source file is resolved only when at least one target needs metadata; translation-only runs do not download PaperVault. The cache is written only when enrichment or translation changes a field.

## Project Structure

- `src/papervault.py`: Download/offline resolution, streaming parser, field conversion, matching and identity/backfill helpers.
- `src/main.py`: One-pass orchestration, deduplication, translation, cache and Issue environment output.
- `src/utils.py`: Existing formatting, translation, code extraction and optional DOI helpers.
- `cached/dblp.yaml`: Persistent reported-paper cache with legacy and PaperVault topic keys.
- `cached/papervault/`: Git-ignored downloaded source artifact.
- `scripts/`: Archive generation and maintenance commands.
