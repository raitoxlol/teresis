# Native excerpts before evaluation

No encoder, generative model, service, trained verifier or answer model.
Keep native expanded retrieval order, branch and revision fixed. Return
literal UTF-8 slices with byte offsets, stable IDs and clipping flags under
one total text budget. Share unused space from shorter hits. Within long
records anchor a window on distinct query concepts, discount common ones
and favor compact matches. Prefer complete sentences where possible.
Never synthesize a missing answer. Remain opt-in.

Compare with plain BM25 and expanded prefixes at identical top three
and 960 total UTF-8 bytes. Include an expanded prefix control that
redistributes unused space identically. Report paired gains and losses
and p50/p95. Include all 500 exposed LongMemEval_S questions, 30
unanswerables reported separately. For 470 answerable questions count
a complete literal reference token sequence inside a returned excerpt
from a gold session. This can count coincidental strings and misses
paraphrases and calculations. Count any annotated session independently.

Transfer test on all SQuAD v1.1 dev questions, one store per article,
one paragraph per record. Require containment of a complete annotated
answer span in the correct paragraph. Report full-text top-three
coverage as a ceiling. Keep the API only if it beats redistributed
expanded prefixes on both pooled evidence measures. No parameter search,
exclusions or tuning on outcomes. No claim of model answer accuracy.
