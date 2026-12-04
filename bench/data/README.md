# Ambig-SWE sample

`sample.jsonl`: one instance per repo from Ambig-SWE (seeded, `random.Random(0)`).

- `underspecified`: the Ambig-SWE text, from `data/underspecified.csv` in github.com/sani903/InteractiveSWEAgents (paper: arXiv 2502.13069).
- `full`: the original issue (`problem_statement`) from SWE-bench Verified (`princeton-nlp/SWE-bench_Verified`, test split), joined on `instance_id`.

All three Ambig-SWE CSVs hold the same short text. They differ only in the per-model 0/1 resolve columns, so the full spec has to come from SWE-bench Verified.
