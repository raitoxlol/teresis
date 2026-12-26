# Agent recall in Chinese and Japanese

Chinese and Japanese put no spaces between words. The `.agent` engine used to keep a whole run of text as
one word, so a question almost never matched. It now indexes such runs as overlapping pairs of characters:
`网关端口` becomes `网关`, `关端` and `端口`. This is a standard method and has no setting to tune.

The built-in models are English. They know 676 Chinese or Japanese vocabulary entries, where a model for
those languages knows thousands. On a question that is mostly in these languages they reordered good word
matches badly, so they now sit it out. A local BERT model with at least 3,000 such entries is still used, and
so is any custom embedder.

## Results

The answer is in the first eight records (%), with the built-in models:

| Questions | BM25 with pairs | before | now | gain, 95% range |
|---|---:|---:|---:|---:|
| MIRACL Chinese, unseen (200) | 50.0 | 24.5 | 52.0 | 18.5 to 36.5 |
| MIRACL Japanese, unseen (200) | 55.5 | 37.0 | 58.0 | 12.0 to 29.5 |
| swe-chat, coding sessions in Chinese (100) | 67.0 | 27.0 | 63.0 | 23.0 to 48.0 |
| swe-chat, coding sessions in Portuguese (36) | 77.8 | 75.0 | 75.0 | identical |
| REALTALK, English chat (664) | 55.4 | 74.1 | 74.1 | identical |

The method, both unseen sets and the rule for shipping were written down before any score. MIRACL ran once,
on the frozen code: `mteb/MIRACLReranking`, dev, 200 questions per language drawn with seed 7, 20,000
passages each. BM25 is SQLite FTS5 over the same kind of pairs, from `huggingface/recall-eval`.

## Limits

- This brings Chinese and Japanese level with plain word search, not above it. No difference from BM25 here is
  larger than chance. Going further needs a model that reads these languages.
- MIRACL is Wikipedia, not agent memory. We have no Japanese agent sessions.
- The English reader does not always hurt. With words alone it lifted MIRACL Chinese from 52.0 to 60.5, but on
  the coding sessions it lowered 63.0 to 59.0. The rule was fixed before the exam, so it stays.
- Thai, Lao, Khmer and Burmese also lack spaces and are not split. Korean has spaces and works as before.
- Only the `.agent` engine changed. The default SQLite store and `.teresis` files are not covered.

## Existing files

Nothing to do. The journal is the same, and a checkpoint written by an older version is converted when it
opens. The derived `-index` file is rebuilt once. Use one version for all processes that share a file, because
each version rebuilds the other's index.
