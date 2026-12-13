# PaperVault 联邦学习检索关键词说明

## 检索模型

Tracker 对 Hugging Face `youngfish42/PaperVault` 的 `cache/cache.jsonl.gz` 做一次流式扫描。标题和摘要规则分别配置，结果取并集，再按规范化标题、URL、DOI 全局去重。

所有文本先进行 Unicode 规范化、大小写折叠、标点/连字符归一化和分词。

### 标题规则

- `|`：OR。
- 空格：AND。
- 每个词项对标题单词做前缀匹配。
- 词项不要求相邻，也不要求顺序一致。

示例：

| 配置 | 可命中 | 说明 |
|------|--------|------|
| `federate` | `federated`, `federates`, `federating` | 核心联邦学习词根 |
| `grad inversion` | `gradient inversion` | `grad` 前缀匹配 `gradient` |
| `communicat effici distribut` | `communication-efficient distributed` | 连字符归一化后按词根匹配 |
| `model merg` | `model merging` | 模型合并方向 |

### 摘要规则

- `|`：OR。
- 词项必须按顺序连续出现，并遵循词边界。
- 最后一个词项允许前缀扩展，例如 `merg` 可匹配 `merging`。
- 不允许把词项散落在不同句子中。

摘要远长于标题，因此不能照搬标题的宽松 AND 规则。摘要关键词应能单独证明主题相关性；只在相关工作或应用场景中顺带提及的宽泛词组会带来噪声。

## 当前标题关键词

```yaml
title_keywords:
  - federate
  - grad inversion
  - FedAvg
  - collaborat learn
  - local SGD
  - communicat effici distribut
  - model merg
  - swarm learn
```

这些方向用于补充标题未出现 `federated` 的论文：

- 梯度反演：攻击与防御研究常只使用 `gradient inversion`。
- FedAvg：理论分析常直接以算法名为题。
- Collaborative Learning：覆盖与联邦学习交叉的协作学习论文。
- Local SGD：覆盖联邦平均相关优化理论。
- Communication-Efficient Distributed：覆盖本地训练、压缩和通信效率研究。
- Model Merging：覆盖模型聚合与通用模型合并技术。
- Swarm Learning：覆盖去中心化、隐私保护的平行研究框架。

## 当前摘要关键词

```yaml
abstract_keywords:
  - federated learning
  - federated training
  - federated optimization
  - gradient inversion
  - gradient leakage
  - FedAvg
  - FedProx
  - local SGD
  - communication efficient distributed
  - model merging
  - swarm learning
```

摘要通道用于发现标题不含上述词根、但正文明确以这些技术为研究对象的论文。例如标题只写方法名，而摘要开头说明其用于联邦训练、梯度泄露或模型合并。

## 为什么标题和摘要不共用完整列表

真实数据 dry-run 显示，`collaborative learning` 和 `collaborative machine learning` 出现在许多推荐、系统、调度、芯片设计等论文摘要中，但往往只是背景或应用描述。它们仍保留在标题通道，因为标题出现这些词时主题信号更强；摘要通道已移除这两个宽泛词组。

`model merging` 等方向虽然也不限于联邦学习，但属于本项目现有追踪范围，因此保留标题和摘要双通道。

## 调整关键词的检查流程

1. 判断词组是否足够具体，优先把宽泛词根放在 `title_keywords`。
2. 为标题前缀、AND/OR、摘要连续短语和词边界添加内联断言。
3. 使用本地数据执行：

   ```bash
   cd src
   PAPERVAULT_CACHE_PATH=D:/git/youngfish/PaperVault/cache/cache.jsonl.gz \
     python main.py run --env=dev --dry_run
   ```

4. 查看 `title-only`、`abstract-only`、`both` 统计，并抽查纯摘要命中的标题和命中规则。
5. 确认噪声可接受后才执行正式缓存写入，避免首次运行产生大量无关翻译和通知。
