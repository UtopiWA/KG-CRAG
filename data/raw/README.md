# Raw paper corpus

此目录保存不可变的原始输入。PDF、运行时元数据、候选缓存和下载日志默认被 Git 忽略，避免提交大型二进制文件或机器相关路径；`.gitkeep` 和本文档用于保留目录与语料说明。

## 当前获取状态（2026-09-27）

`scripts/collect_arxiv_corpus.py` 已建立 140 篇候选池，并完成 110/110 篇 PDF 与元数据下载：其中 22 篇来自显式核心清单，88 篇由 OpenAlex 主题检索发现并通过 arXiv ID 归一化。PDF 总大小约为 392 MiB，均直接来自 arXiv 官方地址。

`scripts/verify_seed_corpus.py` 已独立逐项验证 110 组 PDF/JSON 的文件配对、PDF 文件头、文件大小和 SHA-256，失败数为 0。完整逐篇清单和最近运行结果分别见运行时目录 `papers/`、`metadata/` 与 `collection_report.json`；这些文件默认不提交 Git。

核心论文的 ID、完整标题、年份和主题统一维护在[种子清单](../../configs/seed_papers.json)。其余候选按[采集配置](../../configs/corpus_collection.json)发现与筛选。

## 获取与复核

以下命令在仓库根目录执行。先检查计划，再显式下载。

```powershell
# 只处理人工维护的种子清单
python scripts/fetch_seed_papers.py --dry-run
python scripts/fetch_seed_papers.py

# 查看当前有效数量与默认目标，不联网
python scripts/collect_arxiv_corpus.py --dry-run

# 根据候选缓存/主题查询补齐到默认 110 篇
python scripts/collect_arxiv_corpus.py

# 独立复核所有本地 PDF 和元数据
python scripts/verify_seed_corpus.py
```

批量脚本可用 `--refresh-discovery` 刷新候选，配合 `--discovery-only` 只更新发现结果。默认目标 110 篇，`--target` 的安全上限是 200 篇。

本次批量扩充期间 arXiv Atom Metadata API 不稳定，因此候选发现使用 OpenAlex Works API，并只接收能够解析出 arXiv ID 的记录；作者、摘要、DOI 和 OpenAlex ID 写入标准化元数据，PDF 仍直接来自 arXiv 并通过内容与哈希校验。显式核心清单继续作为无需发现服务即可复现的保底输入。
