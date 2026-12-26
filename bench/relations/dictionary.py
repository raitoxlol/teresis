"""Build an optional POS and noun-type table from Princeton WordNet 3.0."""
import hashlib
from pathlib import Path
import sys
import tarfile

SHA = "658b1ba191f5f98c2e9bae3e25c186013158f30ef779f191d2a44e5d25046dc8"


def generate(path):
    with path.open("rb") as source:
        if hashlib.file_digest(source, "sha256").hexdigest() != SHA:
            raise ValueError("unexpected dictionary")
    types = {}
    parents = {}
    senses = {}
    with tarfile.open(path) as archive:
        for pos in ("noun", "adj", "adv", "verb"):
            with archive.extractfile("dict/data." + pos) as f:
                for line in f:
                    if not line[:1].isdigit():
                        continue
                    fields = line.split(b"|", 1)[0].decode("ascii").split()
                    offset = fields[0]
                    end = 4 + int(fields[3], 16)*2
                    words = [w for w in fields[4:end:2] if w.isalpha() and w.islower()]
                    for word in words:
                        types.setdefault(word, set()).add(pos[0] if pos != "adv" else "r")
                        if pos == "noun":
                            senses.setdefault(word, []).append(offset)
                    if pos == "noun":
                        # Hypernyms only. In particular skip instance links (@i).
                        parents[offset] = [fields[i+1] for i in range(end+1, end+1+4*int(fields[end]), 4)
                                           if fields[i] == "@"]
    for word, tags in sorted(types.items()):
        synsets = senses.get(word, [])
        direct = {parent for s in synsets for parent in parents[s]}
        ancestors = set()
        while direct:
            key = direct.pop()
            if key not in ancestors:
                ancestors.add(key)
                direct.update(parents[key])
        yield " ".join([word, "".join(sorted(tags)), str(len(synsets)), *synsets, *sorted(ancestors)])


if __name__ == "__main__":
    for row in generate(Path(sys.argv[1])):
        print(row)
