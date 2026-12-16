"""Host-side evidence check for simple key=value settings.

Pass the hits from memory_sessions recall and a callback that calls show
with the *same* client, before=0 and after=0. Return {} on denied/missing
reads. A matching quote is evidence, never permission to make an edit.
This cannot establish intent, detect negation, or see unindexed changes.
"""

import re

_ASSIGNMENT = re.compile(r"(?<![\w./-])([\w-]+)=([\w-]+(?:\.[\w-]+)*)(?=[.,!?;]?(?:\s|$))")


def supports_edit(hits, project, key, value, show):
    """Require an unambiguous value and reopen its cited user turn before writing."""
    if not project:
        return False
    matches = {}
    for hit in hits:
        if hit["role"] == "user" and hit["project"] == project:
            for field, proposed in _ASSIGNMENT.findall(hit["snippet"]):
                if field == key:
                    matches[proposed] = hit
    if set(matches) != {value}:
        return False
    hit = matches[value]
    current = show(hit["ref"])
    messages = current.get("messages", [])
    if len(messages) != 1 or current["session"]["project"] != project:
        return False
    turn = messages[0]
    return (f"{current['session']['ref']}#{turn['seq']}" == hit["ref"]
            and turn["role"] == "user" and turn["at"] == hit["at"]
            and " ".join(turn["text"].split()) == hit["snippet"])
