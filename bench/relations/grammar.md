# Testing a dictionary as a grammar aid

The first draft on development data answered with stray adjectives,
part of a verb or another person's name. Before touching the held-out
questions, try a general English dictionary for parts of speech and
type constraints. For example, an adjective before a bicycle might
describe its size, condition or color. Do not build a list of colors
or brands for the test.

Use only lower-case single words, parts of speech and noun type links
from [WordNet 3.0](https://wordnet.princeton.edu/documentation/wndb5wn).
Exclude definitions, examples, instance links, proper names, frequencies
and external facts. Never propose text from the dictionary. The same
question and visible bytes must supply every answer or operand. The
dictionary is a separate, offline research input. No network calls at
query time. No weight fitting.

Run the same C++ reader with that dictionary and with it disabled. Choose
which one is primary on development data **before** the blind run. Keep
the other as a control and publish both, including losses. Apply the
original error budgets to the primary reader alone.
