# TCA_v2 — Modular news backend

## Installation
Use a **private** repository for this workflow: it persists raw source text and unpublished study material. Review each source's access, processing and redistribution terms before use. Private storage is not itself a reuse licence. Keep `CF_ACCOUNT_ID` and `CF_API_TOKEN` as GitHub Actions repository secrets. The workflows use the built-in `GITHUB_TOKEN` with explicit permissions to commit generated JSON. A protected default branch may require a repository configuration change to permit these commits; do not disable protection indiscriminately.

Upload the supplied files to their exact paths (case and spaces matter). Disable/delete the former `daily.yml` and any other old scheduled processing workflows. Keep old `data/state.json` and `data/vocabulary.json` during migration; the common client and vocabulary stage can read them. Do not reset the daily ledger or expose secrets. `scraped_urls.json` is an optional initial empty history; do not overwrite an existing compatible history.

Run **01 - Collect Raw News** from the default branch. The second workflow starts automatically when collection succeeds. To retry AI processing, manually start **02 - Process News with AI**: no ID inputs; it finds an available successful collector artifact. First run the new collector before using manual processing, because older artifacts used a different filename. Successful raw and processed JSON are stored in the repository and uploaded as seven-day artifacts. These are latest-snapshot files, not a historical publication database.

## Repository layout
```
.github/workflows/collect.yml
.github/workflows/process.yml
Data Collection/Python Scripts/collector.py
Data Collection/Python Scripts/feeds.json
Data Collection/Python Scripts/allowed_hosts.json
Data Collection/Data/scraped_urls.json
Cleaned Data/Python Scripts/common.py
Cleaned Data/Python Scripts/01_clean_articles.py
Cleaned Data/Python Scripts/02_extract_facts.py
Cleaned Data/Python Scripts/03_extract_vocabulary.py
Cleaned Data/Data/static_gk_seed.json
requirements.txt
README.md
```

`raw_articles.json`, `collection-report.json`, `cleaned_articles.json`, `quick_facts.json`, `static_facts.json`, `vocabulary.json`, caches, stage reports and `state.json` are generated automatically. Every stage joins on article ID and downstream records also carry an article fingerprint. Check per-stage status and fingerprint before consuming records. A workflow can finish with partial results; a successful checkmark alone does not guarantee content readiness.

## Processing rules
- Collector: concurrent feed and source fetching, 72-hour lookback, per-host limit, URL/title deduplication, original publication date when known. The collection time limit is soft. Undated or insufficient source content is not used for AI article cleaning. PDFs: bounded text extraction from eligible linked PDFs; scans and unsupported documents are not guaranteed. Candidate commercial feeds remain inactive until permissions are reviewed.
- Stage 1: classify actual source text (a bounded excerpt for long articles), reject low relevance, group duplicate events, select source spans only. Python constructs the article verbatim from selected spans. Only separating whitespace may change. Semantic grouping and selection can still miss relevant facts; inspect evidence. Rights review remains pending, so this is not a public-ready feed.
- Stage 2: generate five simple quick facts when supported, preserve source-evidence IDs, run numeric and AI checks. If fewer facts are supported, save the actual count and status rather than invent. Static facts use the inherited curated seed or Wikidata referenced claims (review required). Exact five static facts for arbitrary topics cannot be guaranteed. No independent verification of the referenced pages is performed by this stage.
- Stage 3: extract up to 60 useful English words/phrases per article (configurable), verify source membership, use cached definitions and batched AI generation. Genuine equivalents only; fewer than three are explicitly flagged. Technical terms may not have antonyms. Source text in non-English languages is not translated. Vocabulary and static facts never block saving the cleaned articles.

## Configuration
Defaults: 06:07 IST daily, six AI workers, 8,000 local daily neurons (2,000 reserve). Initial per-run stage caps: cleaning 2,600; facts 2,200; vocabulary 3,200. These caps are local estimates, not Cloudflare account-wide guarantees; old daily usage is retained. Unused stage capacity is not automatically reassigned. Change `AI_STAGE_BUDGET`, `AI_DAILY_BUDGET`, `VOCAB_LIMIT`, `EXAM_THRESHOLD`, and time limits in `process.yml` if measured results warrant it. No mandatory paid API. GitHub private-repository minutes and service quotas still apply. Scheduling and live processing times are not guaranteed.

Run scripts independently from repository root, in order, if dependencies and environment are configured:
```
python -u "Data Collection/Python Scripts/collector.py"
python -u "Cleaned Data/Python Scripts/01_clean_articles.py"
python -u "Cleaned Data/Python Scripts/02_extract_facts.py"
python -u "Cleaned Data/Python Scripts/03_extract_vocabulary.py"
```

Local processing uses `Data Collection/Data/raw_articles.json` unless `RAW_INPUT` is set. The workflow uses the exact downloaded artifact instead. The shared client uses the existing Gemma 4 Cloudflare endpoint and disables thinking mode. Do not run the three AI scripts concurrently: their persisted quota ledger is designed for sequential stages in a single workflow. On partial output, retry processing before the next collection snapshot replaces it. Hard cancellation can lose uncommitted GitHub runner checkpoints; normal soft limits are preferable.

InfinityFree ingestion is intentionally not implemented because the database/API contract has not been provided. Do not publish raw or verbatim extracted text without verifying rights, or unverified facts as confirmed study material.
