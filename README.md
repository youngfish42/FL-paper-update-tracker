# FL-paper-update-tracker

This project is a part of [Awesome-FL](https://github.com/youngfish42/Awesome-FL).

An automated paper tracking bot for **Federated Learning** research. It reads the [PaperVault dataset](https://huggingface.co/datasets/youngfish42/PaperVault), filters papers by venue, year, title and abstract, and opens GitHub Issues for newly discovered papers.

## Features

- **PaperVault metadata**: Uses one continuously updated JSONL.gz dataset for titles, authors, publication links, abstracts and code repositories.
- **Title + abstract search**: Title rules support DBLP-like word-prefix combinations. Abstract rules use stricter contiguous phrases to reduce irrelevant matches.
- **Broad Coverage**: Monitors 40+ leading venues in AI, ML, CV, NLP, systems, security and more.
- **Safe source migration**: Existing `cached/dblp.yaml` entries remain the reported-paper baseline. Normalized title, URL and DOI checks prevent old papers from being reported again.
- **Year-Based Filtering**: Tracks the last 3 years and the next 1 year by default.
- **Auto-Notification**: Creates per-venue GitHub Issue summaries with links to `FL-Papers.md`.
- **Automatic Chinese Translation**: Translates new and cached PaperVault abstracts with Qwen-MT-plus; missing translations are retried on later runs.
- **Automatic Related Code Extraction**: Uses `paper_code` directly, supplements it from abstracts, and synchronizes empty cached fields when PaperVault adds metadata.
- **Optional DOI Backfill**: A standalone script can fill missing DOIs for cached papers.

## Configuration

```yaml
papervault:
  dataset: youngfish42/PaperVault
  filename: cache/cache.jsonl.gz
  venues: [IJCAI, ICML, NIPS]
  title_keywords:
    - federate
    - grad inversion
  abstract_keywords:
    - federated learning
    - gradient inversion
```

Within a title keyword group, `|` means OR and spaces mean AND; tokens may appear anywhere in the title and use word-prefix matching. Abstract groups require the words to occur as a contiguous phrase with word boundaries. Title and abstract results are combined with OR and deduplicated globally.

Set `PAPERVAULT_CACHE_PATH` to use an existing local `cache.jsonl.gz`, or `PAPERVAULT_OFFLINE=1` to reuse the tracker download without refreshing it. `HF_TOKEN` is optional for this public dataset.

## Local Run

```bash
pip install -r requirements.txt
cd src
python main.py run --env=dev --dry_run  # real scan; no cache, translation or GITHUB_ENV writes
python main.py run --env=dev            # update the cache
```

## Supported Conferences & Journals

**AI & Machine Learning** — IJCAI, AAAI, AISTATS, ALT, AI, NeurIPS, ICML, ICLR, COLT, UAI, Machine Learning, JMLR, IEEE TPAMI

**Data Mining, Information Retrieval & Web** — KDD, WSDM, SIGIR, WWW

**Computer Vision & Multimedia** — CVPR, ICCV, ECCV, ACM MM, IJCV

**Natural Language Processing** — ACL, NAACL, EMNLP, COLING

**Security & Privacy** — IEEE S&P, CCS, USENIX Security, NDSS

**Systems, Architecture & Databases** — OSDI, SOSP, ISCA, MLSys, EuroSys, SIGMOD, ICDE, VLDB, ACM TOCS, ACM TOS

**Networking** — SIGCOMM, INFOCOM, MobiCom, NSDI

**Other Related Venues** — DAC, IEEE TPDS, IEEE TCAD, IEEE TC, ICSE, FOCS, STOC

Coverage is determined by the configured PaperVault series and their available editions.

## Notifications and Technical Details

Watch [Awesome-FL](https://github.com/youngfish42/Awesome-FL) for project updates, or watch this repository's automatically created Issues for paper updates. See [TECHNICAL.md](TECHNICAL.md) for deployment, cache, backfill and workflow details.

---

# FL-paper-update-tracker（中文版）

本项目是 [Awesome-FL](https://github.com/youngfish42/Awesome-FL) 的配套子项目，面向**联邦学习**研究自动追踪论文。程序读取 [PaperVault 数据集](https://huggingface.co/datasets/youngfish42/PaperVault)，按刊物、年份、标题和摘要筛选论文，并通过 GitHub Issue 通知新增结果。

## 功能特性

- **统一元数据**：从一个持续更新的 JSONL.gz 文件获取标题、作者、论文链接、英文摘要和代码仓库。
- **标题与摘要双通道检索**：标题支持类似 DBLP 的词根组合查询；摘要采用更严格的连续短语查询以降低噪声。
- **覆盖广泛**：监控人工智能、机器学习、计算机视觉、自然语言处理、系统、安全等领域的 40 余个刊物系列。
- **平滑迁移**：旧 `cached/dblp.yaml` 继续作为已播报基线，通过规范化标题、URL 和 DOI 防止重复通知。
- **年份过滤**：默认追踪近三年及未来一年。
- **自动通知**：按刊物生成 GitHub Issue 计数摘要，并链接到 `FL-Papers.md`。
- **自动中文翻译**：使用 Qwen-MT-plus 翻译新增及缓存论文的 PaperVault 摘要，后续运行会重试缺失翻译。
- **自动代码链接**：优先读取 `paper_code`，从摘要补充 GitHub 链接，并在 PaperVault 后续补充元数据时同步空缓存字段。
- **DOI 回填**：独立脚本可为缓存论文补充缺失 DOI。

## 配置与运行

`papervault.title_keywords` 中，`|` 表示 OR，空格表示 AND；词项不要求相邻，并按标题单词前缀匹配。`papervault.abstract_keywords` 要求词项按顺序连续出现并遵循词边界。两个通道的结果取并集并全局去重。

```bash
pip install -r requirements.txt
cd src
python main.py run --env=dev --dry_run  # 真实扫描，不写缓存、不翻译、不写 GITHUB_ENV
python main.py run --env=dev            # 更新缓存
```

可通过 `PAPERVAULT_CACHE_PATH` 指定本地 `cache.jsonl.gz`，通过 `PAPERVAULT_OFFLINE=1` 禁止刷新并使用已下载文件。公开数据集无需 `HF_TOKEN`。

收录范围由 `config.yaml` 中的 PaperVault 刊物系列及数据集实际包含的届次决定。部署、缓存、回填与工作流说明见 [TECHNICAL.md](TECHNICAL.md)。
