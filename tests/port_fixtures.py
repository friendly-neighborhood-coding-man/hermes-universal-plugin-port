"""Local fixtures for the pinned downloader boundary."""
from pathlib import Path
import shutil


def pinned_fetch(source, commit):
    def fetch(_url, output, *, approved):
        assert approved is True
        path = Path(output) / source.name
        shutil.copytree(source, path)
        return {"source_path": str(path), "commit_sha": commit}

    return fetch
