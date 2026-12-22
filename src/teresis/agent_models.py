"""Local models for agent recall. The native engine runs them, with no other package installed."""
from __future__ import annotations

import hashlib
import os
import tempfile
from os import PathLike
from pathlib import Path
from typing import Sequence

from ._mmap_native import AgentModel

__all__ = ["LocalEncoder", "fetch", "load"]

_HOST = "https://huggingface.co"
_VOCAB = "07eced375cec144d27c900241f3e339478dec958f92fddbc551f295c992038a3"
_FILES = {
    "embed": ("BAAI/bge-small-en-v1.5", "5c38ec7c405ec4b44b94cc5a9bb96e735b38267a", {
        "config.json": "094f8e891b932f2000c92cfc663bac4c62069f5d8af5b5278c4306aef3084750",
        "vocab.txt": _VOCAB,
        "model.safetensors": "3c9f31665447c8911517620762200d2245a2518d6e7208acc78cd9db317e21ad"}),
    "fast": ("cross-encoder/ms-marco-TinyBERT-L2-v2", "81d1926f67cb8eee2c2be17ca9f793c7c3bd20cc", {
        "config.json": "2144195e107cd7ea61556478e7add12986ebfbc3085f924fc0b90c2410604879",
        "vocab.txt": _VOCAB,
        "model.safetensors": "a0e7364ddf91ff7028f1102e1b91ac7a72e3db4061241bd84efe45c72c9af03a"}),
    "reader": ("cross-encoder/ms-marco-MiniLM-L6-v2", "233902d25c440f23af6f7d6e94d2946bac0bee0a", {
        "config.json": "380e02c93f431831be65d99a4e7e5f67c133985bf2e77d9d4eba46847190bacc",
        "vocab.txt": _VOCAB,
        "model.safetensors": "821d1aa69520101d6e0737f78a042ae25b19e5cb9160701909d10434f4aeb0ae"}),
}
_QUERY_PREFIX = "Represent this sentence for searching relevant passages: "


class LocalEncoder:
    """Embeds with a BERT folder: config.json, vocab.txt and float32 model.safetensors."""

    def __init__(self, folder: str | PathLike[str], *, query_prefix: str = "", threads: int = 0):
        self._model = AgentModel(os.fspath(folder))
        if self._model.reads:
            raise ValueError("this model scores passages. Use it as the reader")
        self._prefix, self._threads = query_prefix, threads
        self.name = self._model.name

    def understands(self, text: str) -> bool:
        """False for a mostly Chinese or Japanese text if the vocabulary has few of those characters."""
        return self._model.understands(text)

    def embed(self, texts: Sequence[str]) -> list[list[float]]:
        return self._model.encode(list(texts), self._threads)

    def embed_query(self, texts: Sequence[str]) -> list[list[float]]:
        return self._model.encode([self._prefix + text for text in texts], self._threads)


def default_folder() -> Path:
    return Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "teresis" / "agent-models"


def load(folder: str | PathLike[str] | None = None, *, fast: bool = False) -> tuple[LocalEncoder, AgentModel]:
    """The encoder and reader saved by `teresis agent-models`. Never uses the network.

    `fast` picks the smaller reader. It takes a fraction of the time and finds a little less.
    """
    root = Path(folder) if folder else default_folder()
    reader = root / ("fast" if fast else "reader")
    if not (root / "embed").is_dir() or not reader.is_dir():
        raise ValueError(f"no models in {root}. Run: teresis agent-models --dir {root}")
    return LocalEncoder(root / "embed", query_prefix=_QUERY_PREFIX), AgentModel(str(reader))


def _digest(path: Path) -> str:
    with path.open("rb") as f:
        sha = hashlib.sha256()
        while block := f.read(1 << 20):
            sha.update(block)
    return sha.hexdigest()


def fetch(folder: str | PathLike[str] | None = None, *, say=lambda line: None) -> Path:
    """Download pinned revisions and check every file before it takes its final name."""
    import urllib.request

    root = Path(folder) if folder else default_folder()
    for part, (repository, revision, files) in _FILES.items():
        (root / part).mkdir(parents=True, exist_ok=True)
        for name, expected in files.items():
            target = root / part / name
            if target.is_file() and _digest(target) == expected:
                continue
            say(f"{repository}/{name}")
            handle, partial = tempfile.mkstemp(dir=target.parent, prefix=f".{name}.")
            try:
                with os.fdopen(handle, "wb") as out, urllib.request.urlopen(
                        f"{_HOST}/{repository}/resolve/{revision}/{name}", timeout=60) as source:
                    while block := source.read(1 << 20):
                        out.write(block)
                if _digest(Path(partial)) != expected:
                    raise ValueError(f"checksum mismatch for {repository}/{name}")
                os.chmod(partial, 0o644)
                os.replace(partial, target)
            finally:
                Path(partial).unlink(missing_ok=True)
    return root
